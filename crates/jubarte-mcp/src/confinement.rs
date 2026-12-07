// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

//! Filesystem authority for MCP document operations.

use jubarte_edit::publication::{OutputRoot, PublishReport, StagedFile};
use std::sync::Arc;
use std::{
    collections::VecDeque,
    io::{self, Read},
    path::Path,
};
use tokio::sync::{OwnedSemaphorePermit, Semaphore, watch};

/// Maximum input document size (512 MiB), including growth after metadata checks.
pub const MAX_INPUT_BYTES: u64 = 512 * 1024 * 1024;

fn read_bounded(reader: impl Read, limit: u64) -> Result<Vec<u8>, Error> {
    let mut bytes = Vec::new();
    reader
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(Error::Io)?;
    if bytes.len() as u64 > limit {
        return Err(Error::InputTooLarge);
    }
    Ok(bytes)
}

/// An open directory capability, never an ambient pathname at request time.
/// Outputs must be new: existing input aliases, including hard links with
/// nlink > 1, are refused by the atomic no-clobber installation.
///
/// I/O requires admission; bypassing the gate must not compile.
/// ```compile_fail
/// use jubarte_mcp::confinement::Root;
/// fn bypass(root: &Root) { let _ = root.read("input.docx"); }
/// ```
/// ```compile_fail
/// use jubarte_mcp::confinement::Root;
/// fn bypass(root: &Root) { let _ = root.prepare_new("out.docx", b"bytes"); }
/// ```
/// ```compile_fail
/// use jubarte_mcp::confinement::{Root, CancellationToken};
/// fn bypass(root: &Root) { let _ = root.publish_new("out.docx", b"bytes", &CancellationToken::new()); }
/// ```
pub struct Root {
    output: OutputRoot,
    jobs: JobGate,
}

impl Root {
    /// Open the configured absolute root once, before serving requests.
    pub fn open(path: &Path) -> io::Result<Self> {
        if !path.is_absolute() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "MCP root must be absolute",
            ));
        }
        let canonical = path.canonicalize()?;
        // The identity of what the lookup resolved, so the open below can
        // refuse a directory swapped in between (review of #291).
        #[cfg(unix)]
        let expected = {
            use std::os::unix::fs::MetadataExt;
            let metadata = std::fs::metadata(&canonical)?;
            Some((metadata.dev(), metadata.ino()))
        };
        #[cfg(not(unix))]
        let expected = None;
        let output = OutputRoot::open_confined_as(&canonical, expected)?;
        // On Linux the open above holds an O_PATH handle, which a directory
        // the server may not list (mode 000) still grants; macOS refuses
        // the open itself. Opening the listing once, reading no entry, fails
        // startup on both, before font-index writes are turned off.
        output.list_directory(Path::new(""), 0)?;
        Ok(Self {
            output,
            jobs: JobGate::default(),
        })
    }

    /// Read regular input bytes without reopening the root by pathname.
    pub fn read(&self, permit: &JobPermit, path: &str) -> Result<Vec<u8>, Error> {
        self.read_within(permit, path, MAX_INPUT_BYTES)
    }

    /// [`Self::read`], refusing more than `limit` bytes (at most
    /// [`MAX_INPUT_BYTES`]) with [`Error::InputTooLarge`].
    pub fn read_within(
        &self,
        permit: &JobPermit,
        path: &str,
        limit: u64,
    ) -> Result<Vec<u8>, Error> {
        let limit = limit.min(MAX_INPUT_BYTES);
        self.check_permit(permit)?;
        refuse_private_path(path).map_err(Error::Io)?;
        OutputRoot::validate_read_path(Path::new(path)).map_err(Error::Io)?;
        let file = self
            .output
            .open_regular(Path::new(path))
            .map_err(Error::Io)?;
        if file.metadata().map_err(Error::Io)?.len() > limit {
            return Err(Error::InputTooLarge);
        }
        read_bounded(file, limit)
    }

    /// Bounded, iterative, no-follow document discovery under the held root.
    pub(crate) fn list_documents(
        &self,
        permit: &JobPermit,
    ) -> Result<(Vec<serde_json::Value>, bool), Error> {
        self.check_permit(permit)?;
        let mut pending = VecDeque::from([(String::new(), 0)]);
        let mut files = Vec::new();
        let mut remaining = 5_000;
        let mut truncated = false;
        while let Some((relative, depth)) = pending.pop_front() {
            // The root failing to list is an error, not an empty answer; a
            // nested folder that cannot be listed is skipped.
            let (mut entries, visits, spent) =
                match self.output.list_directory(Path::new(&relative), remaining) {
                    Ok(listed) => listed,
                    Err(error) if relative.is_empty() => return Err(Error::Io(error)),
                    Err(_) => continue,
                };
            remaining -= visits;
            entries.sort_by(|a, b| a.name.cmp(&b.name));
            let mut children = Vec::new();
            for entry in entries {
                if entry.name.starts_with('.')
                    || entry.name.starts_with("~$")
                    || matches!(
                        entry.name.as_str(),
                        "node_modules" | "target" | "__pycache__"
                    )
                {
                    continue;
                }
                let path = if relative.is_empty() {
                    entry.name.clone()
                } else {
                    format!("{relative}/{}", entry.name)
                };
                if OutputRoot::validate_read_path(Path::new(&path)).is_err() {
                    continue;
                }
                if entry.directory {
                    if depth < 6 {
                        children.push((path, depth + 1));
                    } else {
                        truncated = true;
                    }
                } else if entry.name.to_lowercase().ends_with(".docx") {
                    if files.len() == 200 {
                        truncated = true;
                        break;
                    }
                    let modified = entry
                        .modified
                        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                        .and_then(|d| i64::try_from(d.as_secs()).ok())
                        .map(|s| {
                            jubarte_edit::util::datetime::iso8601(
                                jubarte_edit::util::datetime::civil_from_unix_secs(s),
                            )
                        });
                    files.push(
                        serde_json::json!({"path":path,"size":entry.size,"modified":modified}),
                    );
                }
            }
            pending.extend(children);
            if files.len() == 200 {
                // Inspect the already-read entries above, but never open another
                // folder after reaching the cap, even if that folder is empty.
                truncated |= spent || !pending.is_empty();
                break;
            }
            if spent {
                truncated = true;
                break;
            }
        }
        files.sort_by(|a, b| a["path"].as_str().cmp(&b["path"].as_str()));
        Ok((files, truncated))
    }

    /// Shared admission gate. Hold its permit through the engine call and commit.
    pub fn jobs(&self) -> &JobGate {
        &self.jobs
    }

    /// Stage and publish a new output. Cancellation is checked before staging
    /// and immediately before commit. Errors retain partial-publication details.
    pub fn publish_new(
        &self,
        permit: &JobPermit,
        path: &str,
        bytes: &[u8],
        cancel: &CancellationToken,
    ) -> Result<PublishReport, Error> {
        if cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        self.prepare_new(permit, path, bytes)?.commit(cancel)
    }
}

fn refuse_private_path(path: &str) -> io::Result<()> {
    if path
        .split('/')
        .any(jubarte_edit::publication::is_staging_name)
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "private staging path",
        ));
    }
    Ok(())
}

fn validate_path(path: &str) -> io::Result<()> {
    refuse_private_path(path)?;
    OutputRoot::validate_path(Path::new(path))
}

/// The SDK request cancellation token; pass `RequestContext::ct` unchanged.
pub use tokio_util::sync::CancellationToken;

/// Typed admission and publication failures for the tool adapter.
#[derive(Debug)]
pub enum Error {
    /// Queue full.
    Busy,
    /// A cancelled synchronous worker still owns the execution permit.
    Stalled,
    /// Input exceeds the maximum document size, possibly after growing mid-read.
    InputTooLarge,
    /// Cancellation was observed before publication.
    Cancelled,
    /// A path or filesystem operation was refused.
    Io(io::Error),
    /// Publication failed; preserves committed paths and durability warnings.
    Publication(jubarte_edit::publication::PublishError),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InputTooLarge => f.write_str("INPUT_TOO_LARGE: input exceeds 512 MiB"),
            Self::Busy => f.write_str("BUSY: queue full"),
            Self::Stalled => f.write_str(
                "STALLED: cancelled worker still running; wait for exit or restart server",
            ),
            Self::Cancelled => f.write_str("CANCELLED: output was not published"),
            Self::Io(error) => error.fmt(f),
            Self::Publication(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for Error {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io(error) => Some(error),
            Self::Publication(error) => Some(error),
            _ => None,
        }
    }
}

/// One running heavy job and at most four waiters, shared by all tools.
pub struct JobGate {
    admitted: Arc<Semaphore>,
    running: Arc<Semaphore>,
    active: watch::Sender<Option<CancellationToken>>,
}

impl Default for JobGate {
    fn default() -> Self {
        Self {
            admitted: Arc::new(Semaphore::new(5)),
            running: Arc::new(Semaphore::new(1)),
            active: watch::channel(None).0,
        }
    }
}

/// Acquire before spawning blocking work, then move this permit and the request
/// token into the worker. Dropping the request must not release a running job.
pub struct JobPermit {
    _admitted: OwnedSemaphorePermit,
    _running: OwnedSemaphorePermit,
    active: watch::Sender<Option<CancellationToken>>,
    cancel: CancellationToken,
}

impl Drop for JobPermit {
    fn drop(&mut self) {
        // Clear status before releasing the running semaphore. The worker, not
        // its async caller, owns this guard until synchronous work truly exits.
        self.active.send_replace(None);
    }
}

impl JobGate {
    /// Wait for the running job, or refuse immediately when the queue is full.
    /// Dropping/cancelling a waiter releases admission without running the job.
    pub async fn acquire(&self, cancel: &CancellationToken) -> Result<JobPermit, Error> {
        if cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        if self
            .active
            .borrow()
            .as_ref()
            .is_some_and(CancellationToken::is_cancelled)
        {
            return Err(Error::Stalled);
        }
        let admitted = self
            .admitted
            .clone()
            .try_acquire_owned()
            .map_err(|_| Error::Busy)?;
        let mut active = self.active.subscribe();
        let mut acquisition = Box::pin(self.running.clone().acquire_owned());
        loop {
            let running_cancel = active.borrow_and_update().clone().unwrap_or_default();
            let running = tokio::select! {
                biased;
                () = cancel.cancelled() => return Err(Error::Cancelled),
                () = running_cancel.cancelled() => {
                    if active.borrow().as_ref() == Some(&running_cancel) {
                        return Err(Error::Stalled);
                    }
                    // The worker exited while this waiter was suspended.
                    // Its cancelled token no longer owns the running slot.
                    continue;
                }
                changed = active.changed() => {
                    changed.expect("gate retains the status sender");
                    continue;
                }
                permit = &mut acquisition => permit.expect("private semaphore is never closed"),
            };
            self.active.send_replace(Some(cancel.clone()));
            let permit = JobPermit {
                _admitted: admitted,
                _running: running,
                active: self.active.clone(),
                cancel: cancel.clone(),
            };
            // A synchronous status wake can cancel during this same poll.
            // Drop the fully constructed guard so status and both slots reset.
            if cancel.is_cancelled() {
                return Err(Error::Cancelled);
            }
            return Ok(permit);
        }
    }
}

/// A verified, unpublished output. Dropping it removes private staging.
/// The permit must remain alive until commit or abandonment.
/// ```compile_fail
/// use jubarte_mcp::confinement::{Root, JobPermit, CancellationToken};
/// fn release_early(root: &Root, permit: JobPermit) {
///     let pending = root.prepare_new(&permit, "out", b"bytes").unwrap();
///     drop(permit);
///     let _ = pending.commit(&CancellationToken::new());
/// }
/// ```
pub struct PendingOutput<'permit> {
    staged: StagedFile,
    path: String,
    permit: &'permit JobPermit,
}

impl PendingOutput<'_> {
    /// Check the admitted request and caller tokens immediately before the
    /// atomic no-clobber commit. A fresh caller token cannot bypass cancellation
    /// of the request that owns this output.
    /// Cancellation racing with the commit after this check cannot undo it.
    pub fn commit(self, cancel: &CancellationToken) -> Result<PublishReport, Error> {
        if self.permit.cancel.is_cancelled() || cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        self.staged.commit().map_err(|mut error| {
            error.source = output_error(&self.path, error.source);
            Error::Publication(error)
        })
    }
}

impl Root {
    fn check_permit(&self, permit: &JobPermit) -> Result<(), Error> {
        if !Arc::ptr_eq(&self.jobs.running, permit._running.semaphore()) {
            return Err(Error::Io(io::Error::new(
                io::ErrorKind::InvalidInput,
                "permit belongs to another root",
            )));
        }
        if permit.cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        Ok(())
    }

    /// Stage new output bytes without publishing them. The output must not
    /// exist: this also rejects every existing input alias, including hard links.
    pub fn prepare_new<'permit>(
        &self,
        permit: &'permit JobPermit,
        path: &str,
        bytes: &[u8],
    ) -> Result<PendingOutput<'permit>, Error> {
        self.check_permit(permit)?;
        validate_path(path).map_err(Error::Io)?;
        let staged = self
            .output
            .prepare_new(Path::new(path), bytes)
            .map_err(|error| Error::Io(output_error(path, error)))?;
        Ok(PendingOutput {
            staged,
            path: path.to_owned(),
            permit,
        })
    }
}

// Publication is shared with clients that support replacing files. MCP does
// not: provide its own guidance for both preflight and atomic commit refusals.
fn output_error(path: &str, error: io::Error) -> io::Error {
    if error.kind() == io::ErrorKind::AlreadyExists {
        io::Error::new(
            io::ErrorKind::AlreadyExists,
            format!("{path} exists; choose a new out path (this server never replaces files)"),
        )
    } else {
        error
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mcp_confinement_read_bound_handles_growth_and_exact_limit() {
        for (input, limit, accepted) in [
            (b"".as_slice(), 0, true),
            (b"abcd", 4, true),
            (b"abcde", 4, false),
        ] {
            let result = read_bounded(io::Cursor::new(input), limit);
            if accepted {
                assert_eq!(result.unwrap(), input);
            } else {
                assert!(matches!(result, Err(Error::InputTooLarge)));
            }
        }
        let mut reader = io::Cursor::new(b"abcdef");
        assert!(matches!(
            read_bounded(&mut reader, 2),
            Err(Error::InputTooLarge)
        ));
        assert_eq!(
            reader.position(),
            3,
            "must stop after the one-byte overflow probe"
        );
    }

    #[test]
    fn mcp_confinement_errors_preserve_codes_and_publication_details() {
        use std::error::Error as _;

        for (error, code) in [(Error::Busy, "BUSY:"), (Error::Cancelled, "CANCELLED:")] {
            assert!(error.to_string().starts_with(code));
            assert!(error.source().is_none());
        }
        let error = Error::Io(io::Error::new(io::ErrorKind::PermissionDenied, "refused"));
        assert_eq!(error.to_string(), "refused");
        assert_eq!(
            error
                .source()
                .unwrap()
                .downcast_ref::<io::Error>()
                .unwrap()
                .kind(),
            io::ErrorKind::PermissionDenied
        );
        let error = Error::Publication(jubarte_edit::publication::PublishError {
            committed: vec!["saved.docx".into()],
            durability_uncertain: true,
            source: io::Error::other("sync failed"),
            warnings: vec!["cleanup failed".into()],
        });
        let publication = error
            .source()
            .unwrap()
            .downcast_ref::<jubarte_edit::publication::PublishError>()
            .unwrap();
        assert_eq!(publication.committed, vec![Path::new("saved.docx")]);
        assert!(publication.durability_uncertain);
        assert_eq!(publication.warnings, vec!["cleanup failed"]);
        assert_eq!(publication.source().unwrap().to_string(), "sync failed");
        assert!(error.to_string().contains("durability uncertain"));
        assert!(error.to_string().contains("saved.docx"));
    }

    #[test]
    fn mcp_confinement_path_policy() {
        for path in [
            "",
            "..",
            "../sentinel",
            "/etc/passwd",
            "a/../b",
            "./a",
            "a//b",
            "a/",
            "C:\\file",
            "C:file",
            "\\\\server\\share",
            "a\\b",
            "a\0b",
            "NUL",
            "nul.txt",
            "COM1",
            "LPT9",
            "file:stream",
            "x.",
            "x ",
        ] {
            assert!(validate_path(path).is_err(), "accepted {path:?}");
        }
        for path in ["input.docx", "folder/合同.docx", "new folder/out.pdf"] {
            assert!(validate_path(path).is_ok(), "refused {path:?}");
        }
    }
}

#[cfg(test)]
mod job_tests {
    use super::*;
    use std::{
        future::Future,
        pin::Pin,
        task::{Context, Poll, Waker},
    };

    fn poll<F: Future>(future: Pin<&mut F>) -> Poll<F::Output> {
        future.poll(&mut Context::from_waker(Waker::noop()))
    }

    fn ready<T>(value: Poll<Result<T, Error>>) -> T {
        match value {
            Poll::Ready(Ok(value)) => value,
            _ => panic!("expected admission"),
        }
    }

    #[test]
    fn mcp_confinement_job_gate_one_running_four_waiting_fifth_busy() {
        let gate = JobGate::default();
        let token = CancellationToken::new();
        let active = ready(poll(Box::pin(gate.acquire(&token)).as_mut()));
        let mut waiting: Vec<_> = (0..4).map(|_| Box::pin(gate.acquire(&token))).collect();
        for future in &mut waiting {
            assert!(poll(future.as_mut()).is_pending());
        }
        assert!(matches!(
            poll(Box::pin(gate.acquire(&token)).as_mut()),
            Poll::Ready(Err(Error::Busy))
        ));
        drop(active);
        let next = ready(poll(waiting[0].as_mut()));
        for future in &mut waiting[1..] {
            assert!(poll(future.as_mut()).is_pending());
        }
        drop(next);
        let next = ready(poll(waiting[1].as_mut()));
        drop(next);
    }

    #[test]
    fn mcp_confinement_cancelled_running_worker_reports_stalled_until_exit() {
        let gate = JobGate::default();
        let running_token = CancellationToken::new();
        let active = ready(poll(Box::pin(gate.acquire(&running_token)).as_mut()));
        let token = CancellationToken::new();
        let mut waiting: Vec<_> = (0..4).map(|_| Box::pin(gate.acquire(&token))).collect();
        for future in &mut waiting {
            assert!(poll(future.as_mut()).is_pending());
        }
        running_token.cancel();
        for future in &mut waiting {
            assert!(
                matches!(poll(future.as_mut()), Poll::Ready(Err(ref error)) if error.to_string().starts_with("STALLED:")),
                "waiter wedged behind cancelled synchronous work"
            );
        }
        assert!(matches!(
            poll(Box::pin(gate.acquire(&token)).as_mut()),
            Poll::Ready(Err(ref error)) if error.to_string().starts_with("STALLED:")
        ));
        drop(active);
        drop(ready(poll(Box::pin(gate.acquire(&token)).as_mut())));
    }

    #[test]
    fn mcp_confinement_waiter_admitted_after_cancelled_worker_exits() {
        let gate = JobGate::default();
        let running_token = CancellationToken::new();
        let active = ready(poll(Box::pin(gate.acquire(&running_token)).as_mut()));
        let token = CancellationToken::new();
        let mut waiter = Box::pin(gate.acquire(&token));
        assert!(poll(waiter.as_mut()).is_pending());

        running_token.cancel();
        drop(active);
        // The waiter retained the old cancelled token across its pending poll.
        // That token no longer describes a worker that owns the running slot.
        match poll(waiter.as_mut()) {
            Poll::Ready(Ok(permit)) => drop(permit),
            Poll::Ready(Err(error)) => panic!("exited worker refused admission: {error}"),
            Poll::Pending => panic!("exited worker still holds admission"),
        }
    }

    #[test]
    fn mcp_confinement_job_gate_cancel_and_drop_release_queue_capacity() {
        let gate = JobGate::default();
        let token = CancellationToken::new();
        let active = ready(poll(Box::pin(gate.acquire(&token)).as_mut()));
        let cancelled = CancellationToken::new();
        let mut waiter = Box::pin(gate.acquire(&cancelled));
        assert!(poll(waiter.as_mut()).is_pending());
        cancelled.cancel();
        assert!(matches!(
            poll(waiter.as_mut()),
            Poll::Ready(Err(Error::Cancelled))
        ));
        assert!(matches!(
            poll(Box::pin(gate.acquire(&cancelled)).as_mut()),
            Poll::Ready(Err(Error::Cancelled))
        ));
        let mut abandoned = Box::pin(gate.acquire(&token));
        assert!(poll(abandoned.as_mut()).is_pending());
        drop(abandoned);
        let mut waiting: Vec<_> = (0..4).map(|_| Box::pin(gate.acquire(&token))).collect();
        for future in &mut waiting {
            assert!(poll(future.as_mut()).is_pending());
        }
        drop(active);
        for future in &mut waiting {
            drop(ready(poll(future.as_mut())));
        }
        drop(ready(poll(Box::pin(gate.acquire(&token)).as_mut())));
    }
}

#[cfg(test)]
mod wake_tests {
    use super::*;
    use std::{
        future::Future,
        sync::atomic::{AtomicUsize, Ordering},
        task::{Context, Poll, Wake, Waker},
    };

    #[derive(Default)]
    struct WakeCount(AtomicUsize);
    impl Wake for WakeCount {
        fn wake(self: Arc<Self>) {
            self.0.fetch_add(1, Ordering::Relaxed);
        }
    }

    #[test]
    fn mcp_confinement_cancel_during_admission_never_returns_a_permit() {
        struct CancelOnWake(CancellationToken);
        impl Wake for CancelOnWake {
            fn wake(self: Arc<Self>) {
                self.0.cancel();
            }
        }
        let gate = JobGate::default();
        let token = CancellationToken::new();
        let waker = Waker::from(Arc::new(CancelOnWake(token.clone())));
        let mut status = gate.active.subscribe();
        let mut changed = Box::pin(status.changed());
        assert!(
            changed
                .as_mut()
                .poll(&mut Context::from_waker(&waker))
                .is_pending()
        );
        let result = Box::pin(gate.acquire(&token))
            .as_mut()
            .poll(&mut Context::from_waker(Waker::noop()));
        assert!(
            token.is_cancelled(),
            "status wake must cancel during this poll"
        );
        assert!(matches!(result, Poll::Ready(Err(Error::Cancelled))));
        assert!(matches!(
            Box::pin(gate.acquire(&CancellationToken::new()))
                .as_mut()
                .poll(&mut Context::from_waker(Waker::noop())),
            Poll::Ready(Ok(_))
        ));
    }

    #[test]
    fn mcp_confinement_waiter_wakes_and_cancellation_wins_reserved_permit() {
        let gate = JobGate::default();
        let token = CancellationToken::new();
        let mut cx = Context::from_waker(Waker::noop());
        let Poll::Ready(Ok(active)) = Box::pin(gate.acquire(&token)).as_mut().poll(&mut cx) else {
            panic!("first job not admitted")
        };
        let counter = Arc::new(WakeCount::default());
        let waker = Waker::from(counter.clone());
        let mut cx = Context::from_waker(&waker);
        let mut waiting = Box::pin(gate.acquire(&token));
        assert!(waiting.as_mut().poll(&mut cx).is_pending());
        drop(active);
        assert!(
            counter.0.load(Ordering::Relaxed) > 0,
            "release must wake the waiter"
        );
        token.cancel();
        assert!(matches!(
            waiting.as_mut().poll(&mut cx),
            Poll::Ready(Err(Error::Cancelled))
        ));
        let token = CancellationToken::new();
        assert!(matches!(
            Box::pin(gate.acquire(&token)).as_mut().poll(&mut cx),
            Poll::Ready(Ok(_))
        ));
    }
}
