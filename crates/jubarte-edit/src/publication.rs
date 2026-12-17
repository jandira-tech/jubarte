// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

//! Stage complete bytes before replacing outputs. A set has one commit per
//! file; errors name any files already committed. No rollback or delete-old
//! fallback is attempted. Native host filesystems only.

use std::io;
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Phase {
    Write,
    Flush,
    Sync,
    Validate,
    Commit,
    SyncParent,
}

trait Backend {
    type Staged;
    fn stage(&mut self, path: &Path) -> io::Result<Self::Staged>;
    /// Whether `a` and `b` were staged in one directory, as the filesystem
    /// resolved each parent (symlinks, `..`, the output root), not as spelled.
    fn same_parent(&mut self, a: &Self::Staged, b: &Self::Staged) -> io::Result<bool>;
    /// Record `staged`'s name among the names claimed in `holder`'s directory
    /// (one parent); `true` when the volume already holds an equivalent name.
    fn claim_name(&mut self, holder: &Self::Staged, staged: &Self::Staged) -> io::Result<bool>;
    fn step(&mut self, staged: &mut Self::Staged, phase: Phase, bytes: &[u8]) -> io::Result<()>;
    fn cleanup(&mut self, staged: &mut Self::Staged) -> io::Result<()>;
}

/// A successful publication, including any staging cleanup warnings.
#[derive(Debug, Default)]
pub struct PublishReport {
    /// Cleanup failures do not undo installed output.
    pub warnings: Vec<String>,
}

/// A publication failure, including output that has already become visible.
#[derive(Debug)]
pub struct PublishError {
    /// Files committed before the error. An empty list means nothing published.
    pub committed: Vec<PathBuf>,
    /// True when a committed file's parent could not acknowledge durability.
    pub durability_uncertain: bool,
    /// The operation's I/O error.
    pub source: io::Error,
    /// Staging cleanup failures, separate from the original publication error.
    pub warnings: Vec<String>,
}

impl std::fmt::Display for PublishError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if self.source.kind() == io::ErrorKind::CrossesDevices {
            f.write_str("CROSS_DEVICE: staging and target must share a filesystem; ")?;
        }
        write!(
            f,
            "{}; committed outputs: {:?}{}",
            self.source,
            self.committed,
            if self.durability_uncertain {
                "; durability uncertain"
            } else {
                ""
            }
        )
    }
}
impl std::error::Error for PublishError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.source)
    }
}

fn finish(
    result: Result<(), PublishError>,
    warnings: Vec<String>,
) -> Result<PublishReport, PublishError> {
    match result {
        Ok(()) => Ok(PublishReport { warnings }),
        Err(mut error) => {
            error.warnings = warnings;
            Err(error)
        }
    }
}

fn transaction<B: Backend>(
    backend: &mut B,
    files: &[(PathBuf, &[u8])],
) -> Result<PublishReport, PublishError> {
    let mut staged: Vec<(PathBuf, B::Staged)> = Vec::with_capacity(files.len());
    let mut committed = Vec::new();
    let failure = |source: io::Error, path: &Path, committed: &[PathBuf], durability_uncertain| {
        PublishError {
            source: io::Error::new(
                source.kind(),
                format!("writing {}: {source}", path.display()),
            ),
            committed: committed.to_vec(),
            durability_uncertain,
            warnings: vec![],
        }
    };
    let result = (|| {
        // One staged file per distinct parent directory holds the names
        // claimed there: a destination is the parent the filesystem resolved
        // plus a name the volume treats as equal (case, normalization).
        let mut holders: Vec<usize> = Vec::new();
        for (path, bytes) in files {
            let held = backend
                .stage(path)
                .map_err(|e| failure(e, path, &committed, false))?;
            // Retain every staged file, including the one whose next step fails,
            // until the explicit cleanup below has reported its outcome.
            staged.push((path.clone(), held));
            let index = staged.len() - 1;
            let mut holder = None;
            for &candidate in &holders {
                if backend
                    .same_parent(&staged[candidate].1, &staged[index].1)
                    .map_err(|e| failure(e, path, &committed, false))?
                {
                    holder = Some(candidate);
                    break;
                }
            }
            let holder = holder.unwrap_or_else(|| {
                holders.push(index);
                index
            });
            if backend
                .claim_name(&staged[holder].1, &staged[index].1)
                .map_err(|e| failure(e, path, &committed, false))?
            {
                return Err(failure(
                    io::Error::new(io::ErrorKind::InvalidInput, "duplicate output path"),
                    path,
                    &committed,
                    false,
                ));
            }
            let (_, held) = staged.last_mut().expect("just staged");
            for phase in [Phase::Write, Phase::Flush, Phase::Sync, Phase::Validate] {
                backend
                    .step(held, phase, bytes)
                    .map_err(|e| failure(e, path, &committed, false))?;
            }
        }
        for (path, held) in &mut staged {
            backend
                .step(held, Phase::Commit, &[])
                .map_err(|e| failure(e, path, &committed, false))?;
            committed.push(path.clone());
            backend
                .step(held, Phase::SyncParent, &[])
                .map_err(|e| failure(e, path, &committed, true))?;
        }
        Ok(())
    })();
    let warnings = staged
        .iter_mut()
        .filter_map(|(path, held)| {
            backend
                .cleanup(held)
                .err()
                .map(|error| format!("cleaning staging for {}: {error}", path.display()))
        })
        .collect();
    finish(result, warnings)
}

/// One non-symlink directory entry, inspected through an open capability.
#[derive(Debug)]
pub struct DirectoryEntry {
    /// UTF-8 basename (unrepresentable names are skipped).
    pub name: String,
    /// Whether this is a directory; otherwise it is a regular file.
    pub directory: bool,
    /// File size in bytes.
    pub size: u64,
    /// Modification instant, when available.
    pub modified: Option<std::time::SystemTime>,
}

/// A caller-granted directory held open across all operations. Relative path
/// resolution cannot follow a symlink outside this capability, even if a
/// pathname checked earlier is concurrently replaced.
/// Cleanup is a startup operation, unavailable to consumers with arbitrary cutoffs.
/// ```compile_fail
/// use jubarte_edit::publication::OutputRoot;
/// fn sweep_live(root: &OutputRoot) {
///     root.sweep_stale_staging(std::time::SystemTime::now()).unwrap();
/// }
/// ```
pub struct OutputRoot {
    dir: cap_std::fs::Dir,
    server: bool,
    staging: Option<std::sync::Arc<PrivateStaging>>,
}

impl OutputRoot {
    /// Grant access to an existing trusted directory once, before serving callers.
    pub fn open(root: &Path) -> io::Result<Self> {
        Ok(Self {
            dir: cap_std::fs::Dir::open_ambient_dir(root, cap_std::ambient_authority())?,
            server: false,
            staging: None,
        })
    }

    /// Open a server root and recover staging before accepting requests.
    pub fn open_confined(root: &Path) -> io::Result<Self> {
        Self::open_confined_as(root, None)
    }

    /// [`Self::open_confined`], refusing the directory it opened unless it
    /// is the one `expected` names (Unix device and inode, taken when the
    /// path was resolved): a writable parent cannot swap the root between
    /// that lookup and this open. The check comes before staging writes.
    pub fn open_confined_as(root: &Path, expected: Option<(u64, u64)>) -> io::Result<Self> {
        let mut output = Self::open(root)?;
        #[cfg(unix)]
        if let Some(expected) = expected {
            use cap_std::fs::MetadataExt;
            let opened = output.dir.dir_metadata()?;
            if (opened.dev(), opened.ino()) != expected {
                return Err(io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "root changed while it was opened",
                ));
            }
        }
        #[cfg(not(unix))]
        let _ = expected;
        output.server = true;
        match PrivateStaging::open(&output.dir) {
            Ok(staging) => output.staging = Some(std::sync::Arc::new(staging)),
            Err(error) => eprintln!("jubarte: staging unavailable: {error}"),
        }
        Ok(output)
    }

    /// Inspect at most `limit` entries, counting skipped names too.
    /// Returns entries, visits consumed, and whether the budget stopped the scan.
    /// Each path component is opened without following symlinks, from this root.
    /// A failed directory read is an error, even with a `limit` of 0; an entry
    /// whose metadata or name cannot be read is skipped.
    pub fn list_directory(
        &self,
        relative: &Path,
        limit: usize,
    ) -> io::Result<(Vec<DirectoryEntry>, usize, bool)> {
        let mut dir = self.dir.try_clone()?;
        if !relative.as_os_str().is_empty() {
            Self::validate_read_path(relative)?;
            for component in relative.components() {
                dir = open_dir_nofollow(&dir, Path::new(component.as_os_str()))?;
            }
        }
        scan_directory(dir.entries()?, limit, |entry| {
            let metadata = entry.metadata().ok()?;
            if metadata.is_symlink() || !(metadata.is_dir() || metadata.is_file()) {
                return None;
            }
            Some(DirectoryEntry {
                name: entry.file_name().into_string().ok()?,
                directory: metadata.is_dir(),
                size: metadata.len(),
                modified: metadata.modified().ok().map(|time| time.into_std()),
            })
        })
    }

    /// Read a confined file without reopening the root by pathname.
    pub fn read(&self, relative: &Path) -> io::Result<Vec<u8>> {
        // Input names are literal local names. The directory capability itself
        // confines resolution; export portability rules apply only to writes.
        if self.server {
            use std::io::Read;
            let mut bytes = Vec::new();
            self.open_regular(relative)?.read_to_end(&mut bytes)?;
            Ok(bytes)
        } else {
            self.dir.read(relative)
        }
    }

    /// Validate a portable relative input/output name without touching disk.
    pub fn validate_path(relative: &Path) -> io::Result<()> {
        validate_relative(relative)
    }

    /// Validate a host input name, retaining traversal, device and Windows
    /// namespace refusals while allowing ordinary punctuation and Unicode.
    pub fn validate_read_path(relative: &Path) -> io::Result<()> {
        validate_relative_policy(relative, false)
    }

    /// Open only a regular file through this capability. The preflight avoids
    /// opening known devices; the handle check rejects a raced replacement.
    /// On Unix a raced FIFO cannot block the open (O_NONBLOCK).
    pub fn open_regular(&self, relative: &Path) -> io::Result<std::fs::File> {
        Self::validate_read_path(relative)?;
        let regular = |is_file| {
            if is_file {
                Ok(())
            } else {
                Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "input is not a regular file",
                ))
            }
        };
        let mut dir = self.dir.try_clone()?;
        let leaf = if self.server {
            for component in relative.parent().into_iter().flat_map(Path::components) {
                if let std::path::Component::Normal(name) = component {
                    dir = open_dir_nofollow(&dir, Path::new(name))?;
                }
            }
            Path::new(relative.file_name().expect("validated relative filename"))
        } else {
            relative
        };
        let metadata = if self.server {
            dir.symlink_metadata(leaf)?
        } else {
            dir.metadata(leaf)?
        };
        regular(metadata.is_file())?;
        let mut options = cap_std::fs::OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        {
            use cap_std::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NONBLOCK);
        }
        if self.server {
            options._cap_fs_ext_follow(cap_primitives::fs::FollowSymlinks::No);
        }
        let file = dir.open_with(leaf, &options)?;
        regular(file.metadata()?.is_file())?;
        Ok(file.into_std())
    }

    /// Stage a single new file through this root. The caller may discard it or
    /// check cancellation before calling `StagedFile::commit`. Existing targets
    /// (including hard links) are never opened for writing or replaced.
    pub fn prepare_new(&self, relative: &Path, bytes: &[u8]) -> io::Result<StagedFile> {
        validate_relative(relative)?;
        if self.server && self.staging.is_none() {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "private staging unavailable",
            ));
        }
        let mut backend = FsBackend {
            root: Some(&self.dir),
            staging: self.staging.clone(),
            overwrite: false,
            #[cfg(test)]
            fail: None,
            #[cfg(test)]
            fail_cleanup: false,
        };
        let mut staged = backend.stage(relative)?;
        for phase in [Phase::Write, Phase::Flush, Phase::Sync, Phase::Validate] {
            backend.step(&mut staged, phase, bytes)?;
        }
        Ok(staged)
    }

    /// Stage and verify every file before committing any. Replacement is atomic
    /// per file, not across the set. Existing outputs survive all staging errors.
    ///
    /// # Errors
    /// Rejects nonportable paths, escaping symlinks, output symlinks and conflicts.
    /// A commit or durability error reports the files already committed.
    /// Cleanup failures are returned as warnings on either outcome.
    pub fn publish(
        &self,
        files: &[(PathBuf, &[u8])],
        overwrite: bool,
    ) -> Result<PublishReport, PublishError> {
        if self.server && self.staging.is_none() {
            return Err(PublishError {
                committed: vec![],
                durability_uncertain: false,
                warnings: vec![],
                source: io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "private staging unavailable",
                ),
            });
        }
        // Validate all names before even creating output directories.
        for (path, _) in files {
            validate_relative(path).map_err(|source| PublishError {
                committed: vec![],
                durability_uncertain: false,
                warnings: vec![],
                source,
            })?;
        }
        transaction(
            &mut FsBackend {
                root: Some(&self.dir),
                staging: self.staging.clone(),
                overwrite,
                #[cfg(test)]
                fail: None,
                #[cfg(test)]
                fail_cleanup: false,
            },
            files,
        )
    }
}

/// Publish explicitly authorized local paths. Each file's parent is opened
/// once and held through staging, replacement and directory sync. Unlike
/// [`OutputRoot`], this API grants ambient local access (the CLI policy).
/// Replacing a symlink replaces the link itself, never its referent.
///
/// # Errors
/// See [`PublishError`]; no fallback removes an old destination.
/// Cleanup failures are returned as warnings, including after successful installation.
pub fn publish_paths(
    files: &[(PathBuf, &[u8])],
    overwrite: bool,
) -> Result<PublishReport, PublishError> {
    transaction(
        &mut FsBackend {
            root: None,
            staging: None,
            overwrite,
            #[cfg(test)]
            fail: None,
            #[cfg(test)]
            fail_cleanup: false,
        },
        files,
    )
}

/// The exact reserved staging namespace (not a broad `.jubarte-*` glob).
pub fn is_staging_name(name: &str) -> bool {
    // Case-folding volumes (Windows, default macOS) treat any case as the
    // same file, so the reserved form is matched case-insensitively.
    let name = name.to_ascii_lowercase();
    name == STAGING_CONTAINER.to_ascii_lowercase()
        || name
            .strip_prefix(".jubarte-")
            .and_then(|s| s.strip_suffix(".partial"))
            .is_some_and(|s| s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit()))
}

fn open_dir_nofollow(parent: &cap_std::fs::Dir, name: &Path) -> io::Result<cap_std::fs::Dir> {
    let handle = parent.try_clone()?.into_std_file();
    cap_primitives::fs::open_dir_nofollow(&handle, name).map(cap_std::fs::Dir::from_std_file)
}

fn remove_empty_owned(dir: cap_std::fs::Dir) -> io::Result<()> {
    match dir.remove_open_dir() {
        Ok(()) => Ok(()),
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::DirectoryNotEmpty | io::ErrorKind::NotFound
            ) =>
        {
            Ok(())
        }
        Err(e) => Err(e),
    }
}

const STAGING_CONTAINER: &str = ".jubarte-staging";

struct PrivateStaging {
    dir: cap_std::fs::Dir,
    _lock: std::fs::File,
}

impl PrivateStaging {
    fn open(root: &cap_std::fs::Dir) -> io::Result<Self> {
        let builder = private_dir_builder();
        match root.create_dir_with(STAGING_CONTAINER, &builder) {
            Ok(()) => (),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (),
            Err(e) => return Err(e),
        }
        let dir = open_dir_nofollow(root, Path::new(STAGING_CONTAINER))?;
        #[cfg(unix)]
        {
            use cap_std::fs::PermissionsExt;
            if dir.dir_metadata()?.permissions().mode() & 0o777 != 0o700 {
                return Err(io::Error::new(
                    io::ErrorKind::PermissionDenied,
                    "staging container must have mode 0700",
                ));
            }
        }
        let cleanup_error = sweep_owners(&dir).err();
        let name = staging_suffix();
        dir.create_dir_with(&name, &builder)?;
        let owner = open_dir_nofollow(&dir, Path::new(&name))?;
        #[cfg(test)]
        tests::inject_owner_init_failure(&owner);
        let initialized = (|| -> io::Result<std::fs::File> {
            let mut options = private_file_options();
            options.read(true).write(true).create_new(true);
            let lock = owner.open_with("lock", &options)?.into_std();
            // Another server's recovery may hold the lock for a moment
            // while it checks this owner; it never takes a fresh one.
            let mut tries = 0;
            loop {
                match lock.try_lock() {
                    Ok(()) => break,
                    Err(std::fs::TryLockError::WouldBlock) if tries < 100 => {
                        tries += 1;
                        std::thread::sleep(std::time::Duration::from_millis(1));
                    }
                    Err(error) => return Err(error.into()),
                }
            }
            // Publish ownership only after locking. Recovery preserves a live
            // initializer even before its marker has been written.
            use std::io::Write;
            owner
                .open_with(STAGING_MARKER, &options)?
                .write_all(STAGING_MAGIC)?;
            Ok(lock)
        })();
        let lock = match initialized {
            Ok(lock) => lock,
            Err(error) => {
                // We have the owner handle: remove only its initialization
                // files, then the held directory, never the old parent/name.
                let _ = owner.remove_file("lock");
                let _ = owner.remove_file(STAGING_MARKER);
                let _ = owner.remove_open_dir();
                return Err(error);
            }
        };
        if let Some(error) = cleanup_error {
            eprintln!("jubarte: staging cleanup incomplete: {error}");
        }
        Ok(Self {
            dir: owner,
            _lock: lock,
        })
    }
}

fn private_file_options() -> cap_std::fs::OpenOptions {
    let mut options = cap_std::fs::OpenOptions::new();
    options._cap_fs_ext_follow(cap_primitives::fs::FollowSymlinks::No);
    #[cfg(unix)]
    {
        use cap_std::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NONBLOCK);
    }
    options
}

// Only startup can invoke recovery. One total budget covers all dead owners;
// lock errors and cleanup errors are best effort and reported once by the caller.
fn sweep_owners(container: &cap_std::fs::Dir) -> io::Result<()> {
    let mut remaining = 4096;
    let mut first_error = None;
    for entry in container.entries()? {
        if let Err(error) = sweep_entry(&mut remaining) {
            first_error.get_or_insert(error);
            break;
        }
        let result = (|| {
            let entry = entry?;
            let Ok(owner) = open_dir_nofollow(container, Path::new(&entry.file_name())) else {
                return Ok(());
            };
            let was_marked = marked_staging(&owner);
            let mut options = private_file_options();
            options.read(true).write(true);
            let lock = match owner.open_with("lock", &options) {
                Ok(lock) => lock.into_std(),
                Err(error) if !was_marked && error.kind() == io::ErrorKind::NotFound => {
                    return Ok(());
                }
                Err(error) => return Err(error),
            };
            let metadata = lock.metadata()?;
            if !metadata.is_file() {
                return Ok(());
            }
            // A fresh unmarked lock may be an initializer that has created
            // it and not yet taken it: leave it for a later startup.
            if !was_marked
                && metadata
                    .modified()
                    .ok()
                    .and_then(|at| at.elapsed().ok())
                    .is_none_or(|age| age < UNMARKED_OWNER_GRACE)
            {
                return Ok(());
            }
            match lock.try_lock() {
                Ok(()) => (),
                Err(std::fs::TryLockError::WouldBlock) => return Ok(()),
                Err(std::fs::TryLockError::Error(error)) => return Err(error),
            }
            // Recheck under the lock: an initializer may have published its
            // marker since our first read. Unmarked owners are lock-only;
            // unfamiliar contents (including an invalid marker) stay intact.
            let marked = marked_staging(&owner);
            if marked {
                sweep_staging(&owner, &mut remaining)?;
            }
            // Preserve unfamiliar entries and retain the marker for later recovery.
            for entry in owner.entries()? {
                sweep_entry(&mut remaining)?;
                let name = entry?.file_name();
                if name != "lock" && !(marked && name == STAGING_MARKER) {
                    return Ok(());
                }
            }
            if marked {
                owner.remove_file(STAGING_MARKER)?;
            }
            owner.remove_file("lock")?;
            drop(lock);
            remove_empty_owned(owner)
        })();
        if let Err(error) = result {
            first_error.get_or_insert(error);
        }
    }
    first_error.map_or(Ok(()), Err)
}

fn private_dir_builder() -> cap_std::fs::DirBuilder {
    let builder = cap_std::fs::DirBuilder::new();
    #[cfg(unix)]
    let builder = {
        use cap_std::fs::DirBuilderExt;
        let mut builder = builder;
        builder.mode(0o700);
        builder
    };
    builder
}

const STAGING_MARKER: &str = ".jubarte-owner-v1";
/// How long recovery leaves an unmarked, lock-only owner alone: another
/// server may have created its lock and not yet taken it. A live
/// initializer marks its owner within microseconds; an interrupted one
/// stays unmarked, and a later startup reaps it once this has passed.
const UNMARKED_OWNER_GRACE: std::time::Duration = std::time::Duration::from_secs(60);
const STAGING_MAGIC: &[u8] = b"jubarte private staging v1\n";

fn marked_staging(dir: &cap_std::fs::Dir) -> bool {
    use std::io::Read;
    let mut options = private_file_options();
    options.read(true);
    let Ok(file) = dir.open_with(STAGING_MARKER, &options) else {
        return false;
    };
    if !file
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() == STAGING_MAGIC.len() as u64)
    {
        return false;
    }
    let mut bytes = Vec::new();
    file.take(STAGING_MAGIC.len() as u64 + 1)
        .read_to_end(&mut bytes)
        .is_ok()
        && bytes == STAGING_MAGIC
}

fn sweep_staging(dir: &cap_std::fs::Dir, remaining: &mut usize) -> io::Result<()> {
    let mut work = vec![(dir.try_clone()?, 0usize)];
    while let Some((dir, depth)) = work.pop() {
        // Inaccessible, vanished or virtual directories cannot contain staging we
        // can safely inspect. Refuse to traverse them, rather than opening aliases.
        let entries = match dir.entries() {
            Ok(entries) => entries,
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::NotADirectory
                        | io::ErrorKind::NotFound
                        | io::ErrorKind::PermissionDenied
                ) =>
            {
                continue;
            }
            Err(e) => return Err(e),
        };
        for entry in entries {
            sweep_entry(remaining)?;
            let entry = entry?;
            let Ok(metadata) = entry.metadata() else {
                continue;
            };
            if !metadata.is_dir() || metadata.is_symlink() {
                continue;
            }
            let name = entry.file_name();
            let Ok(child) = open_dir_nofollow(&dir, Path::new(&name)) else {
                continue;
            };
            if name.to_str().is_some_and(is_staging_name) {
                if !marked_staging(&child) {
                    continue;
                }
                for item in child.entries()? {
                    sweep_entry(remaining)?;
                    let item = item?;
                    let metadata = item.metadata()?;
                    if metadata.is_symlink() {
                        continue;
                    }
                    if item.file_name() == "bytes" && metadata.is_file() {
                        item.remove_file()?;
                    } else if item.file_name() == "names" && metadata.is_dir() {
                        let names = open_dir_nofollow(&child, Path::new("names"))?;
                        for claim in names.entries()? {
                            sweep_entry(remaining)?;
                            let claim = claim?;
                            let metadata = claim.metadata()?;
                            if metadata.is_file() && !metadata.is_symlink() {
                                claim.remove_file()?;
                            }
                        }
                        remove_empty_owned(names)?;
                    }
                }
                child.remove_file(STAGING_MARKER)?;
                remove_empty_owned(child)?;
            } else {
                if depth >= 32 {
                    return Err(io::Error::other("staging sweep depth budget exhausted"));
                }
                work.push((child, depth + 1));
            }
        }
    }
    Ok(())
}

fn sweep_entry(remaining: &mut usize) -> io::Result<()> {
    *remaining = remaining
        .checked_sub(1)
        .ok_or_else(|| io::Error::other("staging sweep entry budget exhausted"))?;
    Ok(())
}

fn validate_relative(path: &Path) -> io::Result<()> {
    validate_relative_policy(path, true)
}

// Windows and APFS limit components in UTF-16 units; Unix byte-oriented
// filesystems use bytes. Export names retain the stricter portable byte bound.
fn component_units(part: &str, export: bool) -> usize {
    if !export && cfg!(any(windows, target_os = "macos")) {
        part.encode_utf16().count()
    } else {
        part.len()
    }
}

fn validate_relative_policy(path: &Path, export: bool) -> io::Result<()> {
    let bad = || {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            format!(
                "unsafe {} path: {}",
                if export { "export" } else { "input" },
                path.display()
            ),
        )
    };
    let text = path.to_str().ok_or_else(bad)?;
    // A drive prefix (`C:x`) means a drive only on Windows and in a portable
    // export name. On Unix `a:notes.docx` is an ordinary input name.
    if text.is_empty()
        || ((export || cfg!(windows))
            && text.as_bytes().get(1) == Some(&b':')
            && text.as_bytes()[0].is_ascii_alphabetic())
    {
        return Err(bad());
    }
    for part in text.split('/') {
        if part.is_empty()
            || part == "."
            || part == ".."
            || part.eq_ignore_ascii_case(STAGING_CONTAINER)
            || component_units(part, export) > 255
            || ((export || cfg!(windows)) && part.ends_with(['.', ' ']))
            || part.chars().any(|c| {
                c.is_control()
                    || ((export || cfg!(windows)) && c == '\\')
                    || ((export || cfg!(windows))
                        && matches!(c, ':' | '<' | '>' | '"' | '|' | '?' | '*'))
                    || (export
                        && matches!(c, '%' | '\u{061c}' | '\u{200e}' | '\u{200f}'
                        | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' | '\u{feff}'))
            })
        {
            return Err(bad());
        }
        let stem = part
            .split('.')
            .next()
            .unwrap_or("")
            .trim_end()
            .to_ascii_uppercase();
        if (export || cfg!(windows))
            && (matches!(
                stem.as_str(),
                "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
            ) || ["COM", "LPT"].iter().any(|prefix| {
                stem.strip_prefix(prefix).is_some_and(|n| {
                    matches!(
                        n,
                        "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
                    )
                })
            }))
        {
            return Err(bad());
        }
    }
    Ok(())
}

struct FsBackend<'a> {
    root: Option<&'a cap_std::fs::Dir>,
    staging: Option<std::sync::Arc<PrivateStaging>>,
    overwrite: bool,
    #[cfg(test)]
    fail: Option<Phase>,
    #[cfg(test)]
    fail_cleanup: bool,
}
/// Own only directories whose creation succeeded in this job. Held handles
/// identify them even if a name is replaced. Drop deepest-first, after all
/// staged handles have closed (Windows denies deletion of open directories).
#[derive(Default)]
struct CreatedDirs(Vec<cap_std::fs::Dir>);

impl Drop for CreatedDirs {
    fn drop(&mut self) {
        while let Some(dir) = self.0.pop() {
            // Nonempty means a committed output or another writer now owns
            // content here. Never recurse or delete that content.
            let _ = dir.remove_open_dir();
        }
    }
}

/// Verified bytes held in private staging beside an authorized local output.
/// Dropping an uncommitted file removes its staging directory best effort.
pub struct StagedFile {
    path: PathBuf,
    parent: cap_std::fs::Dir,
    scratch: Option<cap_std::fs::Dir>,
    scratch_parent: cap_std::fs::Dir,
    _owner: Option<std::sync::Arc<PrivateStaging>>,
    scratch_name: Option<String>,
    names: std::sync::OnceLock<cap_std::fs::Dir>,
    file: Option<cap_std::fs::File>,
    target: std::ffi::OsString,
    overwrite: bool,
    #[cfg(test)]
    fail_cleanup: bool,
    // Must drop after parent, scratch and file.
    _created: CreatedDirs,
}
impl StagedFile {
    /// Write, flush, sync and verify bytes without changing the destination.
    pub fn prepare(path: &Path, bytes: &[u8], overwrite: bool) -> io::Result<Self> {
        let mut backend = FsBackend {
            root: None,
            staging: None,
            overwrite,
            #[cfg(test)]
            fail: None,
            #[cfg(test)]
            fail_cleanup: false,
        };
        let mut staged = backend.stage(path)?;
        for phase in [Phase::Write, Phase::Flush, Phase::Sync, Phase::Validate] {
            backend.step(&mut staged, phase, bytes)?;
        }
        Ok(staged)
    }

    /// The bytes of the entry this commit replaces, read through the held
    /// parent without following a symlink; `None` when no entry is there.
    /// A caller that replaces a file it read (`--in-place`) compares them
    /// with what it read: a path bounced after staging cannot then redirect
    /// the commit onto a file nobody read (#331).
    ///
    /// # Errors
    /// The entry is not a regular file, or reading it fails.
    pub fn replaced_bytes(&self) -> io::Result<Option<Vec<u8>>> {
        let name = Path::new(&self.target);
        let not_regular = || {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "the entry the commit replaces is not a regular file",
            )
        };
        match self.parent.symlink_metadata(name) {
            Ok(metadata) if metadata.is_file() => (),
            Ok(_) => return Err(not_regular()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e),
        }
        let mut options = cap_std::fs::OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        {
            use cap_std::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NONBLOCK);
        }
        options._cap_fs_ext_follow(cap_primitives::fs::FollowSymlinks::No);
        let mut file = self.parent.open_with(name, &options)?;
        if !file.metadata()?.is_file() {
            return Err(not_regular());
        }
        let mut bytes = Vec::new();
        io::Read::read_to_end(&mut file, &mut bytes)?;
        Ok(Some(bytes))
    }

    /// Install the verified bytes, then acknowledge parent-directory durability.
    /// A durability error names the output that has already committed.
    pub fn commit(mut self) -> Result<PublishReport, PublishError> {
        let mut backend = FsBackend {
            root: None,
            staging: None,
            overwrite: self.overwrite,
            #[cfg(test)]
            fail: None,
            #[cfg(test)]
            fail_cleanup: false,
        };
        let result = (|| {
            backend
                .step(&mut self, Phase::Commit, &[])
                .map_err(|source| PublishError {
                    committed: vec![],
                    durability_uncertain: false,
                    source,
                    warnings: vec![],
                })?;
            backend
                .step(&mut self, Phase::SyncParent, &[])
                .map_err(|source| PublishError {
                    committed: vec![self.path.clone()],
                    durability_uncertain: true,
                    source,
                    warnings: vec![],
                })
        })();
        let warnings = self
            .cleanup()
            .err()
            .map(|error| format!("cleaning staging for {}: {error}", self.path.display()))
            .into_iter()
            .collect();
        finish(result, warnings)
    }

    /// Remove staging after closing all of its handles. Safe to call again.
    /// A swapped symlink is refused; its referent must never be traversed.
    fn cleanup(&mut self) -> io::Result<()> {
        drop(self.file.take());
        let Some(name) = self.scratch_name.as_ref() else {
            return Ok(());
        };
        #[cfg(test)]
        if self.fail_cleanup {
            return Err(io::Error::other("injected cleanup"));
        }
        let substituted_symlink = self
            .scratch_parent
            .symlink_metadata(name)
            .is_ok_and(|metadata| metadata.is_symlink());
        // Remove only our staging entries through the held directory. Never
        // recurse through `name`: a different real directory may occupy it.
        if let Some(scratch) = self.scratch.as_ref() {
            match scratch.remove_file("bytes") {
                Ok(()) => (),
                Err(error) if error.kind() == io::ErrorKind::NotFound => (),
                Err(error) => return Err(error),
            }
        }
        if let Some(names) = self.names.take() {
            for entry in names.entries()? {
                names.remove_file(entry?.file_name())?;
            }
            names.remove_open_dir()?;
        }
        if let Some(scratch) = self.scratch.as_ref() {
            match scratch.remove_file(STAGING_MARKER) {
                Ok(()) => (),
                Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                Err(e) => return Err(e),
            }
        }
        // cap-std removes the held directory, locating its identity on Unix and
        // its handle-derived path on Windows, never a replacement at the old name.
        if let Some(scratch) = self.scratch.take() {
            scratch.remove_open_dir()?;
        }
        self.scratch_name = None;
        if substituted_symlink {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "preserved substituted staging symlink",
            ));
        }
        Ok(())
    }
}

/// Windows directory handles are read-only, but `FlushFileBuffers` needs
/// `GENERIC_WRITE`. NTFS journals metadata; directory sync is a no-op there.
/// Reopening the parent for writing by path would break root confinement (D35).
fn sync_directory_for_platform(
    windows: bool,
    sync: impl FnOnce() -> io::Result<()>,
) -> io::Result<()> {
    if windows { Ok(()) } else { sync() }
}

/// cap-std opens directories `O_PATH` on Linux, and `fsync` on an `O_PATH`
/// descriptor is EBADF (#1351). Opening `.` through the handle gives a
/// readable descriptor without walking a path, so confinement holds (D35).
fn sync_directory_handle(dir: &cap_std::fs::Dir) -> io::Result<()> {
    sync_directory_for_platform(cfg!(windows), || {
        dir.open_with(".", cap_std::fs::OpenOptions::new().read(true))?
            .into_std()
            .sync_all()
    })
}

/// Acknowledge directory durability using a held directory handle (no-op on Windows).
pub fn sync_directory(path: &Path) -> io::Result<()> {
    let dir = cap_std::fs::Dir::open_ambient_dir(path, cap_std::ambient_authority())?;
    sync_directory_handle(&dir)
}

impl Drop for StagedFile {
    fn drop(&mut self) {
        let _ = self.cleanup();
    }
}

/// Attributes that belong to the destination and must move onto the staged
/// inode. A kernel security label stays behind: the kernel applies it, and
/// refusing the replacement because that label cannot be reset would fail
/// an ordinary publish.
#[cfg(unix)]
fn copy_replaced_xattrs(from: &cap_std::fs::File, to: &cap_std::fs::File) -> io::Result<()> {
    use std::os::unix::io::{AsRawFd, RawFd};
    use xattr::FileExt;

    struct Handle<'a>(&'a cap_std::fs::File);

    impl AsRawFd for Handle<'_> {
        fn as_raw_fd(&self) -> RawFd {
            self.0.as_raw_fd()
        }
    }

    impl xattr::FileExt for Handle<'_> {}

    let from = Handle(from);
    let to = Handle(to);
    let names = match from.list_xattr() {
        Ok(names) => names,
        Err(error) if error.kind() == io::ErrorKind::Unsupported => return Ok(()),
        Err(error) => return Err(error),
    };
    for name in names {
        if !replaced_xattr(&name) {
            continue;
        }
        if let Some(value) = from.get_xattr(&name)? {
            to.set_xattr(&name, &value)?;
        }
    }
    Ok(())
}

#[cfg(all(unix, target_os = "linux"))]
fn replaced_xattr(name: &std::ffi::OsStr) -> bool {
    let bytes = name.as_encoded_bytes();
    bytes.starts_with(b"user.") || bytes.starts_with(b"system.posix_acl_")
}

#[cfg(all(unix, not(target_os = "linux")))]
fn replaced_xattr(name: &std::ffi::OsStr) -> bool {
    let bytes = name.as_encoded_bytes();
    !bytes.starts_with(b"system.") && !macos_kernel_label(bytes)
}

/// A label the macOS kernel owns: userspace gets EPERM writing
/// `com.apple.rootless` or a `com.apple.system.` name, and the kernel sets
/// `com.apple.provenance` and `com.apple.macl` on the new inode itself.
#[cfg(all(unix, not(target_os = "linux")))]
fn macos_kernel_label(name: &[u8]) -> bool {
    name.starts_with(b"com.apple.system.")
        || matches!(
            name,
            b"com.apple.rootless" | b"com.apple.provenance" | b"com.apple.macl"
        )
}

impl Backend for FsBackend<'_> {
    type Staged = StagedFile;
    fn stage(&mut self, path: &Path) -> io::Result<StagedFile> {
        use cap_std::fs::{Dir, DirBuilder, OpenOptions};
        let parent = path
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        let target = path
            .file_name()
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "output has no filename"))?
            .to_os_string();
        let mut created = CreatedDirs::default();
        let parent = if let Some(root) = self.root {
            let mut dir = root.try_clone()?;
            for component in parent.components() {
                if let std::path::Component::Normal(name) = component {
                    let made = match dir.create_dir(name) {
                        Ok(()) => true,
                        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => false,
                        Err(e) => return Err(e),
                    };
                    let child = if self.staging.is_some() {
                        open_dir_nofollow(&dir, Path::new(name))?
                    } else {
                        dir.open_dir(name)?
                    };
                    if made {
                        created.0.push(child.try_clone()?);
                        sync_directory_handle(&dir)?;
                    }
                    dir = child;
                }
            }
            dir
        } else {
            Dir::open_ambient_dir(parent, cap_std::ambient_authority())?
        };
        let mut permissions = None;
        match parent.symlink_metadata(&target) {
            Ok(metadata) => {
                if !self.overwrite {
                    return Err(io::Error::new(
                        io::ErrorKind::AlreadyExists,
                        format!(
                            "{} exists; pass overwrite=true or --force to replace it",
                            path.display()
                        ),
                    ));
                }
                if metadata.is_dir() || (self.root.is_some() && metadata.is_symlink()) {
                    return Err(io::Error::new(
                        io::ErrorKind::PermissionDenied,
                        format!("output is a directory or symlink: {}", path.display()),
                    ));
                }
                if metadata.is_file() {
                    permissions = Some(metadata.permissions());
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e),
        }
        // Open the destination before `parent` and `target` move into the
        // staged file. The attributes are read from this handle.
        #[cfg(unix)]
        let source = if permissions.is_some() {
            Some(parent.open(&target)?)
        } else {
            None
        };
        let builder = DirBuilder::new();
        #[cfg(unix)]
        let builder = {
            use cap_std::fs::DirBuilderExt;
            let mut builder = builder;
            builder.mode(0o700);
            builder
        };
        let name = format!(".jubarte-{}.partial", staging_suffix());
        // Exclusive mkdir: a collision is an error, never an existing staging area.
        let scratch_parent = self
            .staging
            .as_ref()
            .map_or(&parent, |s| &s.dir)
            .try_clone()?;
        scratch_parent.create_dir_with(&name, &builder)?;
        // On open failure we cannot prove which directory now occupies the name.
        let scratch = open_dir_nofollow(&scratch_parent, Path::new(&name))?;
        let mut staged = StagedFile {
            path: path.to_path_buf(),
            parent,
            scratch: Some(scratch),
            scratch_parent,
            _owner: self.staging.clone(),
            scratch_name: Some(name),
            names: std::sync::OnceLock::new(),
            file: None,
            target,
            overwrite: self.overwrite,
            #[cfg(test)]
            fail_cleanup: self.fail_cleanup,
            _created: created,
        };
        let mut options = OpenOptions::new();
        options.read(true).write(true).create_new(true);
        #[cfg(unix)]
        {
            use cap_std::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        {
            use std::io::Write;
            staged
                .scratch
                .as_ref()
                .expect("open staging directory")
                .open_with(STAGING_MARKER, &options)?
                .write_all(STAGING_MAGIC)?;
        }
        // The staged inode becomes the output: private staging (the MCP
        // server) keeps it 0o600, an ordinary publish gets the platform's
        // default creation mode less the umask, as `File::create` does.
        let options = if self.staging.is_none() {
            let mut ordinary = OpenOptions::new();
            ordinary.read(true).write(true).create_new(true);
            ordinary
        } else {
            options
        };
        staged.file = Some(
            staged
                .scratch
                .as_ref()
                .expect("open staging directory")
                .open_with("bytes", &options)?,
        );
        if let Some(permissions) = permissions {
            let file = staged.file.as_ref().expect("open staging file");
            file.set_permissions(permissions)?;
            // Mode bits are on the staged inode. Attributes are not, and the
            // later rename drops whatever still sits on the old inode.
            #[cfg(unix)]
            if let Some(source) = source.as_ref() {
                copy_replaced_xattrs(source, file)?;
            }
        }
        Ok(staged)
    }
    fn cleanup(&mut self, staged: &mut StagedFile) -> io::Result<()> {
        staged.cleanup()
    }
    fn same_parent(&mut self, a: &StagedFile, b: &StagedFile) -> io::Result<bool> {
        Ok(
            same_file::Handle::from_file(a.parent.try_clone()?.into_std_file())?
                == same_file::Handle::from_file(b.parent.try_clone()?.into_std_file())?,
        )
    }
    fn claim_name(&mut self, holder: &StagedFile, staged: &StagedFile) -> io::Result<bool> {
        // The names live in a private directory inside `holder`'s staging, on
        // the destination's volume, so the volume itself decides equality.
        // Retain the owned handle until cleanup so a replacement is never removed.
        const NAMES: &str = "names";
        let scratch = holder.scratch.as_ref().expect("open staging directory");
        if holder.names.get().is_none() {
            let builder = cap_std::fs::DirBuilder::new();
            #[cfg(unix)]
            let builder = {
                use cap_std::fs::DirBuilderExt;
                let mut builder = builder;
                builder.mode(0o700);
                builder
            };
            // Even an empty foreign directory is not ours to clean up.
            scratch.create_dir_with(NAMES, &builder)?;
            let names = open_dir_nofollow(scratch, Path::new(NAMES))?;
            holder
                .names
                .set(names)
                .map_err(|_| io::Error::other("name registry already initialized"))?;
        }
        let names = holder.names.get().expect("owned name registry");
        match names.symlink_metadata(&staged.target) {
            Ok(_) => return Ok(true),
            Err(error) if error.kind() == io::ErrorKind::NotFound => (),
            Err(error) => return Err(error),
        }
        names.open_with(
            &staged.target,
            cap_std::fs::OpenOptions::new().write(true).create_new(true),
        )?;
        Ok(false)
    }
    fn step(&mut self, staged: &mut StagedFile, phase: Phase, bytes: &[u8]) -> io::Result<()> {
        use std::io::{Read, Seek, SeekFrom, Write};
        #[cfg(test)]
        if self.fail == Some(phase) {
            if phase == Phase::Commit {
                staged
                    .scratch
                    .as_ref()
                    .expect("open staging directory")
                    .remove_file("bytes")?;
            } else {
                return Err(io::Error::other(format!("injected {phase:?}")));
            }
        }
        let file = staged.file.as_mut().expect("open staging file");
        match phase {
            Phase::Write => file.write_all(bytes),
            Phase::Flush => file.flush(),
            Phase::Sync => file.sync_all(),
            Phase::Validate => {
                file.seek(SeekFrom::Start(0))?;
                if file.metadata()?.len() != bytes.len() as u64 {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "staged output length mismatch",
                    ));
                }
                let mut buffer = [0; 8192];
                for chunk in bytes.chunks(buffer.len()) {
                    file.read_exact(&mut buffer[..chunk.len()])?;
                    if buffer[..chunk.len()] != *chunk {
                        return Err(io::Error::new(
                            io::ErrorKind::InvalidData,
                            "staged output bytes mismatch",
                        ));
                    }
                }
                Ok(())
            }
            Phase::Commit if staged.overwrite => staged
                .scratch
                .as_ref()
                .expect("open staging directory")
                .rename("bytes", &staged.parent, &staged.target),
            // hard_link is an atomic no-clobber installation, including when a
            // hostile writer creates the target after the initial check.
            Phase::Commit => staged
                .scratch
                .as_ref()
                .expect("open staging directory")
                .hard_link("bytes", &staged.parent, &staged.target),
            Phase::SyncParent => sync_directory_handle(&staged.parent),
        }
    }
}

/// A staging-directory suffix: 32 lowercase hex characters hashed from the
/// process id, a process-wide counter and the clock, through two freshly
/// seeded hashers, so two staging areas never share a name without a uuid
/// dependency (the exclusive `create_dir_with` below still makes a
/// collision an error, never an existing staging area).
fn staging_suffix() -> String {
    use std::hash::BuildHasher;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::time::{SystemTime, UNIX_EPOCH};

    static COUNTER: AtomicU64 = AtomicU64::new(0);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64);
    let pid = u64::from(std::process::id());
    let count = COUNTER.fetch_add(1, Ordering::Relaxed);
    let one = std::hash::RandomState::new().hash_one((pid, count, nanos));
    let two = std::hash::RandomState::new().hash_one((nanos, count, pid));
    format!("{one:016x}{two:016x}")
}

/// Walk a directory listing for [`OutputRoot::list_directory`]: visit at most
/// `limit` items, keeping what `keep` accepts. A failed read of the listing
/// itself is returned before the budget is checked, so the zero-limit probe
/// still sees it; std ends a listing after such an error, and skipping it
/// would answer a short listing as if it were whole (CodeRabbit on
/// arthrod/jubarte#444).
fn scan_directory<T>(
    items: impl Iterator<Item = io::Result<T>>,
    limit: usize,
    mut keep: impl FnMut(T) -> Option<DirectoryEntry>,
) -> io::Result<(Vec<DirectoryEntry>, usize, bool)> {
    let mut entries = Vec::new();
    let mut visits = 0;
    for item in items {
        let item = item?;
        if visits == limit {
            return Ok((entries, visits, true));
        }
        visits += 1;
        entries.extend(keep(item));
    }
    Ok((entries, visits, false))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    fn listed(name: &str) -> Option<DirectoryEntry> {
        Some(DirectoryEntry {
            name: name.to_owned(),
            directory: false,
            size: 0,
            modified: None,
        })
    }

    fn read_error() -> io::Error {
        io::Error::other("directory read failed")
    }

    #[test]
    fn a_failed_directory_read_fails_the_listing_even_the_zero_limit_probe() {
        for limit in [0, 1, 5] {
            let items = vec![Err(read_error()), Ok("a")].into_iter();
            assert!(
                scan_directory(items, limit, listed).is_err(),
                "limit {limit}"
            );
        }
        let items = vec![Ok("a"), Err(read_error())].into_iter();
        assert!(scan_directory(items, 5, listed).is_err());
    }

    #[test]
    fn readable_and_empty_listings_keep_their_budget_answer() {
        let empty = std::iter::empty::<io::Result<&str>>();
        let (entries, visits, truncated) = scan_directory(empty, 0, listed).expect("empty");
        assert!(entries.is_empty() && visits == 0 && !truncated);
        let items = vec![Ok("a"), Ok("b")].into_iter();
        let (_, visits, truncated) = scan_directory(items, 0, listed).expect("probe");
        assert_eq!((visits, truncated), (0, true));
        let items = vec![Ok("a"), Ok("skip"), Ok("b")].into_iter();
        let keep = |name: &str| (name != "skip").then(|| listed(name)).flatten();
        let (entries, visits, truncated) = scan_directory(items, 5, keep).expect("listing");
        let names: Vec<_> = entries.into_iter().map(|entry| entry.name).collect();
        assert_eq!(
            (names, visits, truncated),
            (vec!["a".to_owned(), "b".to_owned()], 3, false)
        );
    }

    // Review of #291 (CodeAnt): a root whose identity changed between the
    // lookup and the open is refused before staging touches it.
    #[cfg(unix)]
    #[test]
    fn a_swapped_root_is_refused_before_staging() {
        use std::os::unix::fs::MetadataExt;
        let temp = tempfile::tempdir().unwrap();
        let metadata = std::fs::metadata(temp.path()).unwrap();
        let wrong = (metadata.dev(), metadata.ino() + 1);
        let error = OutputRoot::open_confined_as(temp.path(), Some(wrong))
            .err()
            .expect("a mismatched root is refused");
        assert_eq!(error.kind(), io::ErrorKind::PermissionDenied);
        assert!(!temp.path().join(STAGING_CONTAINER).exists());
        let right = (metadata.dev(), metadata.ino());
        assert!(OutputRoot::open_confined_as(temp.path(), Some(right)).is_ok());
    }

    // Review of #289 (CodeAnt): a new file the CLI publishes gets the
    // ordinary mode (0o666 less the umask), not the private 0o600.
    #[cfg(unix)]
    #[test]
    fn a_new_cli_output_gets_the_ordinary_mode() {
        use std::os::unix::fs::PermissionsExt;
        let temp = tempfile::tempdir().unwrap();
        let reference = temp.path().join("reference");
        std::fs::File::create(&reference).unwrap();
        let ordinary = std::fs::metadata(&reference).unwrap().permissions().mode() & 0o777;
        let output = temp.path().join("out.docx");
        publish_paths(&[(output.clone(), b"new")], false).unwrap();
        let mode = std::fs::metadata(&output).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, ordinary, "{mode:o} against {ordinary:o}");
    }

    // Review of #289 (CodeAnt): Windows and default macOS volumes fold
    // case, so an uppercase staging name is the same reserved file.
    #[test]
    fn staging_names_match_whatever_their_case() {
        let hex = "0123456789abcdef0123456789abcdef";
        assert!(is_staging_name(&format!(".jubarte-{hex}.partial")));
        assert!(is_staging_name(&format!(
            ".JUBARTE-{}.PARTIAL",
            hex.to_uppercase()
        )));
        assert!(is_staging_name(&format!(".Jubarte-{hex}.Partial")));
        assert!(!is_staging_name(".jubarte-0123.partial"));
        assert!(!is_staging_name(&format!(
            ".jubarte-{}g.partial",
            &hex[1..]
        )));
    }

    std::thread_local! {
        static OWNER_INIT_COLLISION: std::cell::Cell<Option<&'static str>> = const {
            std::cell::Cell::new(None)
        };
    }

    pub(super) fn inject_owner_init_failure(owner: &cap_std::fs::Dir) {
        if let Some(name) = OWNER_INIT_COLLISION.take() {
            owner.write(name, b"injected create_new collision").unwrap();
        }
    }

    struct OwnerInitCollision;

    impl OwnerInitCollision {
        fn at(name: &'static str) -> Self {
            OWNER_INIT_COLLISION.set(Some(name));
            Self
        }
    }

    impl Drop for OwnerInitCollision {
        fn drop(&mut self) {
            OWNER_INIT_COLLISION.set(None);
        }
    }

    // Filesystem integration: inject real create_new failures after the owner
    // handle is obtained, without changing the process's permissions or limits.
    fn assert_owner_initialization_cleanup(collision: &'static str) {
        let temp = tempfile::tempdir().unwrap();
        std::fs::write(temp.path().join("input"), b"still readable").unwrap();
        let _fault = OwnerInitCollision::at(collision);
        let root = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(root.staging.is_none(), "fault must prevent initialization");
        assert_eq!(root.read(Path::new("input")).unwrap(), b"still readable");
        assert!(root.prepare_new(Path::new("out"), b"bytes").is_err());
        assert_eq!(
            std::fs::read_dir(temp.path().join(STAGING_CONTAINER))
                .unwrap()
                .count(),
            0,
            "failed {collision} initialization leaked an owner"
        );
    }

    #[test]
    fn owner_initialization_failure_at_lock_removes_held_directory() {
        assert_owner_initialization_cleanup("lock");
    }

    #[test]
    fn owner_initialization_failure_at_marker_removes_held_directory() {
        assert_owner_initialization_cleanup(STAGING_MARKER);
    }

    // Filesystem integration: an unlocked lock-only owner is an interrupted
    // initialization; neither a locked initializer nor unknown contents are.
    #[test]
    fn unmarked_owner_recovery_preserves_live_and_unfamiliar_entries() {
        let temp = tempfile::tempdir().unwrap();
        let root =
            cap_std::fs::Dir::open_ambient_dir(temp.path(), cap_std::ambient_authority()).unwrap();
        root.create_dir_with(STAGING_CONTAINER, &private_dir_builder())
            .unwrap();
        let container = root.open_dir(STAGING_CONTAINER).unwrap();
        for name in [
            "dead",
            "live",
            "fresh",
            "foreign",
            "invalid-marker",
            "no-lock",
        ] {
            container.create_dir(name).unwrap();
            if name != "no-lock" {
                container.write(Path::new(name).join("lock"), b"").unwrap();
            }
        }
        // An interrupted initializer's lock is old; "fresh" is one that has
        // created its lock and not yet taken it (review of #289, CodeAnt).
        let old = std::time::SystemTime::now() - 2 * UNMARKED_OWNER_GRACE;
        for name in ["dead", "live"] {
            std::fs::File::options()
                .write(true)
                .open(temp.path().join(STAGING_CONTAINER).join(name).join("lock"))
                .unwrap()
                .set_modified(old)
                .unwrap();
        }
        container.write("foreign/bytes", b"keep").unwrap();
        container
            .write(Path::new("invalid-marker").join(STAGING_MARKER), b"unknown")
            .unwrap();
        let lock = container
            .open_with(
                "live/lock",
                cap_std::fs::OpenOptions::new().read(true).write(true),
            )
            .unwrap()
            .into_std();
        lock.try_lock().unwrap();

        let _first = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(
            !container.exists("dead"),
            "unmarked dead owner survived recovery"
        );
        assert!(
            container.exists("live/lock"),
            "concurrent initializer lost its lock"
        );
        assert!(
            container.exists("fresh/lock"),
            "an initializer between creating and taking its lock was reaped"
        );
        assert_eq!(container.read("foreign/bytes").unwrap(), b"keep");
        assert!(container.exists("foreign/lock"));
        assert_eq!(
            container
                .read(Path::new("invalid-marker").join(STAGING_MARKER))
                .unwrap(),
            b"unknown"
        );
        assert!(container.exists("invalid-marker/lock"));
        assert!(container.exists("no-lock"));

        drop(lock);
        let _second = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(
            !container.exists("live"),
            "exited initializer survived recovery"
        );
    }

    #[cfg(unix)]
    #[test]
    #[ignore = "requires JUBARTE_TEST_MOUNT_ROOT with a mounted child filesystem"]
    fn cross_volume_publication_refuses_without_partial_state() {
        use std::os::unix::fs::MetadataExt;
        let path =
            PathBuf::from(std::env::var_os("JUBARTE_TEST_MOUNT_ROOT").expect("mount fixture root"));
        assert_ne!(
            std::fs::metadata(&path).unwrap().dev(),
            std::fs::metadata(path.join("mounted")).unwrap().dev()
        );
        let root = OutputRoot::open_confined(&path).unwrap();
        let pending = root
            .prepare_new(Path::new("mounted/new/child/output"), b"must not publish")
            .unwrap();
        let error = pending.commit().unwrap_err();
        assert_eq!(error.source.kind(), io::ErrorKind::CrossesDevices);
        assert!(error.committed.is_empty());
        assert!(
            !path.join("mounted/new").exists(),
            "created target chain must roll back"
        );
        assert!(error.to_string().starts_with("CROSS_DEVICE:"), "{error}");
    }

    #[test]
    fn unavailable_private_staging_cannot_fall_back_to_user_directories() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::write(temp.path().join(STAGING_CONTAINER), b"user file").unwrap();
        let root = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(root.prepare_new(Path::new("out"), b"bytes").is_err());
        assert!(root.publish(&[("out".into(), b"bytes")], false).is_err());
        assert!(!temp.path().join("out").exists());
    }

    #[cfg(unix)]
    #[test]
    fn server_private_container_refuses_case_and_symlink_aliases() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let root = OutputRoot::open_confined(temp.path()).unwrap();
        std::fs::write(
            temp.path().join(STAGING_CONTAINER).join("secret"),
            b"private",
        )
        .unwrap();
        symlink(STAGING_CONTAINER, temp.path().join("alias")).unwrap();
        for path in [
            ".jubarte-staging/secret",
            ".JUBARTE-STAGING/secret",
            "alias/secret",
        ] {
            assert!(root.open_regular(Path::new(path)).is_err(), "read {path}");
            assert!(root.read(Path::new(path)).is_err(), "raw read {path}");
        }
        for path in [".JUBARTE-STAGING/out", "alias/out"] {
            assert!(
                root.prepare_new(Path::new(path), b"x").is_err(),
                "write {path}"
            );
        }
    }

    #[test]
    fn dead_owner_is_recovered_but_live_and_unmarked_owners_survive() {
        let temp = tempfile::tempdir().unwrap();
        let first = OutputRoot::open_confined(temp.path()).unwrap();
        let owner = &first.staging.as_ref().unwrap().dir;
        let name = ".jubarte-0123456789abcdef0123456789abcdef.partial";
        owner.create_dir(name).unwrap();
        let abandoned = owner.open_dir(name).unwrap();
        abandoned.write(STAGING_MARKER, STAGING_MAGIC).unwrap();
        abandoned.write("bytes", b"abandoned").unwrap();
        let foreign = temp.path().join(STAGING_CONTAINER).join("foreign");
        std::fs::create_dir(&foreign).unwrap();
        std::fs::write(foreign.join("bytes"), b"keep").unwrap();
        let second = OutputRoot::open_confined(temp.path()).unwrap();
        assert_eq!(abandoned.read("bytes").unwrap(), b"abandoned");
        drop(abandoned);
        let owned_name = std::fs::read_dir(temp.path().join(STAGING_CONTAINER))
            .unwrap()
            .map(Result::unwrap)
            .find(|e| e.path().join(name).exists())
            .unwrap()
            .path();
        drop(first);
        let _third = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(!owned_name.exists(), "dead owner survived recovery");
        assert_eq!(std::fs::read(foreign.join("bytes")).unwrap(), b"keep");
        assert!(
            second
                .staging
                .as_ref()
                .unwrap()
                .dir
                .read(STAGING_MARKER)
                .is_ok()
        );
    }

    #[test]
    fn second_server_preserves_live_staging_even_after_root_drop() {
        let temp = tempfile::tempdir().unwrap();
        let first = OutputRoot::open_confined(temp.path()).unwrap();
        let pending = first.prepare_new(Path::new("out"), b"live").unwrap();
        drop(first);
        let second = OutputRoot::open_confined(temp.path()).unwrap();
        pending.commit().unwrap();
        assert_eq!(second.read(Path::new("out")).unwrap(), b"live");
    }

    #[test]
    fn server_staging_is_central_and_never_walks_user_tree() {
        let temp = tempfile::tempdir().unwrap();
        let legacy = temp
            .path()
            .join("user/.jubarte-0123456789abcdef0123456789abcdef.partial");
        std::fs::create_dir_all(&legacy).unwrap();
        std::fs::write(legacy.join(STAGING_MARKER), STAGING_MAGIC).unwrap();
        std::fs::write(legacy.join("bytes"), b"user data").unwrap();
        let root = OutputRoot::open_confined(temp.path()).unwrap();
        assert!(legacy.join("bytes").exists(), "must not walk user tree");
        assert!(temp.path().join(".jubarte-staging").is_dir());
        let pending = root
            .prepare_new(Path::new("deep/nested/output"), b"new bytes")
            .unwrap();
        assert_eq!(
            std::fs::read_dir(temp.path().join("deep/nested"))
                .unwrap()
                .count(),
            0
        );
        pending.commit().unwrap();
        assert_eq!(
            root.read(Path::new("deep/nested/output")).unwrap(),
            b"new bytes"
        );
    }

    #[cfg(unix)]
    #[test]
    fn cleanup_failure_does_not_prevent_reading_root() {
        use std::os::unix::fs::PermissionsExt;
        let temp = tempfile::tempdir().unwrap();
        let container = temp.path().join(STAGING_CONTAINER);
        std::fs::create_dir(&container).unwrap();
        std::fs::set_permissions(&container, std::fs::Permissions::from_mode(0o700)).unwrap();
        let owner = container.join("dead");
        std::fs::create_dir(&owner).unwrap();
        std::fs::write(owner.join(STAGING_MARKER), STAGING_MAGIC).unwrap();
        std::fs::write(owner.join("lock"), b"").unwrap();
        let stale = owner.join(".jubarte-0123456789abcdef0123456789abcdef.partial");
        std::fs::create_dir(&stale).unwrap();
        std::fs::write(stale.join(STAGING_MARKER), STAGING_MAGIC).unwrap();
        std::fs::write(stale.join("bytes"), b"stale").unwrap();
        std::fs::write(temp.path().join("input"), b"readable").unwrap();
        std::fs::set_permissions(&stale, std::fs::Permissions::from_mode(0o500)).unwrap();
        let result = OutputRoot::open_confined(temp.path());
        // A process that ignores directory modes (root) removes `stale`
        // anyway, so there is no mode left to restore; reading still holds.
        if stale.exists() {
            std::fs::set_permissions(&stale, std::fs::Permissions::from_mode(0o700)).unwrap();
        }
        assert_eq!(
            result.unwrap().read(Path::new("input")).unwrap(),
            b"readable"
        );
    }

    #[test]
    fn sweep_has_depth_and_entry_budgets() {
        let temp = tempfile::tempdir().unwrap();
        let root = OutputRoot::open(temp.path()).unwrap();
        let mut path = temp.path().to_path_buf();
        for _ in 0..34 {
            path.push("d");
            std::fs::create_dir(&path).unwrap();
        }
        assert!(
            sweep_staging(&root.dir, &mut 4096).is_err(),
            "depth limit missing"
        );
        let wide = tempfile::tempdir().unwrap();
        for n in 0..4097 {
            std::fs::write(wide.path().join(n.to_string()), b"").unwrap();
        }
        let root = OutputRoot::open(wide.path()).unwrap();
        assert!(
            sweep_staging(&root.dir, &mut 4096).is_err(),
            "entry limit missing"
        );
    }

    // Filesystem integration: ownership markers gate crash recovery.
    #[test]
    fn sweep_preserves_unmarked_lookalikes() {
        let temp = tempfile::tempdir().unwrap();
        let name = ".jubarte-0123456789abcdef0123456789abcdef.partial";
        let fake = temp.path().join(name);
        std::fs::create_dir(&fake).unwrap();
        std::fs::write(fake.join("bytes"), b"user data").unwrap();
        let root = OutputRoot::open(temp.path()).unwrap();
        sweep_staging(&root.dir, &mut 4096).unwrap();
        assert_eq!(std::fs::read(fake.join("bytes")).unwrap(), b"user data");
    }

    #[test]
    fn read_names_follow_host_units_and_device_policy() {
        // `a:notes.docx` is an ordinary Unix name, and a drive-relative
        // path on Windows.
        for name in ["aux.docx", "nul.txt", "com1", "CON", "a\\b", "a:notes.docx"] {
            assert_eq!(
                OutputRoot::validate_read_path(Path::new(name)).is_ok(),
                !cfg!(windows),
                "{name}"
            );
            assert!(OutputRoot::validate_path(Path::new(name)).is_err());
        }
        let unicode = "漢".repeat(120);
        assert_eq!(
            OutputRoot::validate_read_path(Path::new(&unicode)).is_ok(),
            cfg!(any(windows, target_os = "macos"))
        );
        assert!(OutputRoot::validate_read_path(Path::new(&"a".repeat(256))).is_err());
        assert!(OutputRoot::validate_read_path(Path::new(&"😀".repeat(128))).is_err());
    }

    #[test]
    fn staging_suffixes_are_unique_and_hex() {
        let suffixes: Vec<String> = (0..10_000).map(|_| staging_suffix()).collect();
        let distinct: std::collections::HashSet<&String> = suffixes.iter().collect();
        assert_eq!(distinct.len(), suffixes.len(), "every suffix is distinct");
        for suffix in &suffixes {
            assert_eq!(suffix.len(), 32, "{suffix}: 32 characters");
            assert!(
                suffix
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
                "{suffix}: lowercase hex only"
            );
        }
    }

    // Filesystem integration probes: exercise actual handle lifetime and hard links.
    #[test]
    fn cleanup_failure_is_reported_after_install_and_alongside_publish_failure() {
        for phase in [
            None,
            Some(Phase::Write),
            Some(Phase::Commit),
            Some(Phase::SyncParent),
        ] {
            let temp = tempfile::tempdir().unwrap();
            let root = OutputRoot::open(temp.path()).unwrap();
            let mut backend = FsBackend {
                root: Some(&root.dir),
                staging: None,
                overwrite: false,
                fail: phase,
                fail_cleanup: true,
            };
            let result = transaction(&mut backend, &[("output".into(), b"Alice")]);
            let installed = phase.is_none() || phase == Some(Phase::SyncParent);
            assert_eq!(temp.path().join("output").exists(), installed);
            if installed {
                assert_eq!(root.read(Path::new("output")).unwrap(), b"Alice");
            }
            let warnings = match result {
                Ok(report) => {
                    assert!(phase.is_none());
                    report.warnings
                }
                Err(error) => {
                    assert!(phase.is_some());
                    assert_eq!(
                        error.committed,
                        if installed {
                            vec![PathBuf::from("output")]
                        } else {
                            vec![]
                        }
                    );
                    assert_eq!(error.durability_uncertain, phase == Some(Phase::SyncParent));
                    if phase == Some(Phase::Commit) {
                        assert_eq!(error.source.kind(), io::ErrorKind::NotFound);
                    } else {
                        assert!(
                            error
                                .source
                                .to_string()
                                .contains(&format!("injected {:?}", phase.unwrap()))
                        );
                    }
                    error.warnings
                }
            };
            assert_eq!(warnings.len(), 1);
            assert!(
                warnings[0].contains("injected cleanup"),
                "cleanup failure was swallowed: {warnings:?}"
            );
        }
    }

    #[test]
    fn prepared_commit_reports_cleanup_failure_after_install() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("output");
        let mut staged = StagedFile::prepare(&path, b"Bob", false).unwrap();
        staged.fail_cleanup = true;
        let result = staged.commit();
        assert_eq!(std::fs::read(path).unwrap(), b"Bob");
        let report = result.unwrap();
        assert_eq!(report.warnings.len(), 1);
        assert!(report.warnings[0].contains("injected cleanup"));
    }

    #[test]
    fn every_publish_path_removes_partial_directories() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("output");
        // Fresh replacement, forced replacement, then no-overwrite hard-link commit.
        for overwrite in [true, true, false] {
            if !overwrite {
                std::fs::remove_file(&output).unwrap();
            }
            let report = publish_paths(&[(output.clone(), b"Carol Diaz")], overwrite).unwrap();
            assert!(report.warnings.is_empty(), "{report:?}");
            assert_no_partials(temp.path());
            assert_eq!(std::fs::read(&output).unwrap(), b"Carol Diaz");
        }
        for phase in [
            Phase::Write,
            Phase::Flush,
            Phase::Sync,
            Phase::Validate,
            Phase::Commit,
            Phase::SyncParent,
        ] {
            let mut backend = FsBackend {
                root: None,
                staging: None,
                overwrite: true,
                fail: Some(phase),
                fail_cleanup: false,
            };
            let error = transaction(
                &mut backend,
                &[
                    (output.clone(), b"Alice"),
                    (temp.path().join("second"), b"Bob"),
                ],
            )
            .unwrap_err();
            assert!(error.warnings.is_empty(), "{error:?}");
            assert_no_partials(temp.path());
        }
    }

    fn assert_no_partials(parent: &Path) {
        let partials: Vec<_> = std::fs::read_dir(parent)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .filter(|name| {
                let name = name.to_string_lossy();
                name.starts_with(".jubarte-") && name.ends_with(".partial")
            })
            .collect();
        assert!(partials.is_empty(), "staging leftovers: {partials:?}");
    }

    #[cfg(unix)]
    #[test]
    fn cleanup_refuses_a_swapped_scratch_symlink() {
        let temp = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        std::fs::write(outside.path().join("keep"), b"Carol Diaz").unwrap();
        let path = temp.path().join("output");
        let staged = StagedFile::prepare(&path, b"Alice", false).unwrap();
        let name = std::fs::read_dir(temp.path())
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .file_name();
        std::fs::rename(temp.path().join(&name), temp.path().join("held")).unwrap();
        std::os::unix::fs::symlink(outside.path(), temp.path().join(&name)).unwrap();
        let result = staged.commit();
        assert_eq!(
            std::fs::read(outside.path().join("keep")).unwrap(),
            b"Carol Diaz"
        );
        assert!(
            temp.path()
                .join(&name)
                .symlink_metadata()
                .unwrap()
                .is_symlink()
        );
        let report = format!("{result:?}");
        assert!(
            report.contains("symlink"),
            "swapped symlink was not reported: {report}"
        );
    }

    /// A forced replacement keeps a user attribute that lived on the old inode.
    #[cfg(unix)]
    #[test]
    fn a_forced_replacement_keeps_the_destination_user_xattr() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("output");
        std::fs::write(&output, b"old").unwrap();
        // The crate the copy itself uses, so Linux and macOS both run it.
        match xattr::set(&output, "user.jubarte", b"kept") {
            Ok(()) => {}
            // A file system with no user attributes has nothing to keep.
            Err(error) if error.kind() == std::io::ErrorKind::Unsupported => return,
            Err(error) => panic!("could not set the user attribute: {error}"),
        }
        let report = publish_paths(&[(output.clone(), b"new")], true).unwrap();
        assert!(report.warnings.is_empty(), "{report:?}");
        assert_eq!(std::fs::read(&output).unwrap(), b"new");
        assert_eq!(
            xattr::get(&output, "user.jubarte").unwrap().as_deref(),
            Some(b"kept".as_slice()),
            "overwrite dropped the destination extended attribute"
        );
    }

    /// macOS labels the kernel owns stay behind: userspace cannot write
    /// `com.apple.rootless` or `com.apple.system.*` (EPERM), and the kernel
    /// sets `com.apple.provenance` and `com.apple.macl` itself. Copying them
    /// would fail an ordinary forced publish. Other names still move.
    #[cfg(target_os = "macos")]
    #[test]
    fn macos_kernel_labels_are_left_for_the_kernel() {
        use std::ffi::OsStr;
        for name in [
            "com.apple.rootless",
            "com.apple.system.Security",
            "com.apple.provenance",
            "com.apple.macl",
        ] {
            assert!(!replaced_xattr(OsStr::new(name)), "{name} must stay behind");
        }
        for name in ["user.jubarte", "com.apple.quarantine", "com.example.tag"] {
            assert!(replaced_xattr(OsStr::new(name)), "{name} must move");
        }
    }

    #[test]
    fn windows_directory_sync_is_a_noop() {
        let mut called = false;
        let result = sync_directory_for_platform(true, || {
            called = true;
            Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "read-only directory",
            ))
        });
        assert!(
            result.is_ok(),
            "Windows directory sync must succeed: {result:?}"
        );
        assert!(!called, "Windows must not attempt the directory sync");
    }

    #[test]
    fn unix_directory_sync_calls_the_operation_and_preserves_its_result() {
        for kind in [None, Some(io::ErrorKind::PermissionDenied)] {
            let mut called = false;
            let result = sync_directory_for_platform(false, || {
                called = true;
                match kind {
                    None => Ok(()),
                    Some(kind) => Err(io::Error::new(kind, "read-only directory")),
                }
            });
            assert!(called, "Unix must attempt the directory sync");
            assert_eq!(result.as_ref().err().map(io::Error::kind), kind);
            if let Err(error) = result {
                assert_eq!(error.to_string(), "read-only directory");
            }
        }
    }

    /// cap-std opens directories `O_PATH` on Linux, and `fsync` on an
    /// `O_PATH` descriptor is EBADF (#1351): every publication failed after
    /// its commit there, with "durability uncertain".
    #[test]
    fn a_cap_std_directory_handle_can_be_synced() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::create_dir(temp.path().join("sub")).unwrap();
        let dir =
            cap_std::fs::Dir::open_ambient_dir(temp.path(), cap_std::ambient_authority()).unwrap();
        sync_directory_handle(&dir).expect("an ambient directory handle syncs");
        sync_directory_handle(&dir.open_dir("sub").unwrap())
            .expect("a directory opened through a handle syncs");
        sync_directory(temp.path()).expect("sync_directory syncs");
    }

    /// Deterministic filesystem fake: all state and injected failures stay in memory.
    struct Memory {
        visible: BTreeMap<PathBuf, Vec<u8>>,
        fail: Option<(usize, Phase)>,
        count: usize,
        order: Vec<(usize, Phase)>,
        fail_stage: Option<usize>,
        claimed: std::collections::BTreeSet<PathBuf>,
    }
    impl Memory {
        fn new(fail: Option<(usize, Phase)>) -> Self {
            Self {
                visible: [
                    (PathBuf::from("a"), b"old a".to_vec()),
                    (PathBuf::from("b"), b"old b".to_vec()),
                ]
                .into(),
                fail,
                count: 0,
                order: vec![],
                fail_stage: None,
                claimed: std::collections::BTreeSet::new(),
            }
        }
    }
    impl Backend for Memory {
        type Staged = (usize, PathBuf, Vec<u8>);
        fn stage(&mut self, path: &Path) -> io::Result<Self::Staged> {
            let id = self.count;
            self.count += 1;
            if self.fail_stage == Some(id) {
                return Err(io::Error::other("injected staging creation failure"));
            }
            Ok((id, path.into(), vec![]))
        }
        fn cleanup(&mut self, _staged: &mut Self::Staged) -> io::Result<()> {
            Ok(())
        }
        fn same_parent(&mut self, a: &Self::Staged, b: &Self::Staged) -> io::Result<bool> {
            Ok(a.1.parent() == b.1.parent())
        }
        fn claim_name(
            &mut self,
            _holder: &Self::Staged,
            staged: &Self::Staged,
        ) -> io::Result<bool> {
            Ok(!self.claimed.insert(staged.1.clone()))
        }
        fn step(
            &mut self,
            staged: &mut Self::Staged,
            phase: Phase,
            bytes: &[u8],
        ) -> io::Result<()> {
            let (id, path, held) = staged;
            self.order.push((*id, phase));
            if self.fail == Some((*id, phase)) {
                return Err(io::Error::other(format!("injected {phase:?}")));
            }
            match phase {
                Phase::Write => *held = bytes.to_vec(),
                Phase::Commit => {
                    self.visible.insert(path.clone(), held.clone());
                }
                _ => (),
            }
            Ok(())
        }
    }
    fn files() -> [(PathBuf, &'static [u8]); 2] {
        [("a".into(), b"new a"), ("b".into(), b"new b")]
    }

    fn fs_failure(phase: Phase) {
        let temp = tempfile::tempdir().unwrap();
        std::fs::write(temp.path().join("output"), b"old output").unwrap();
        let root = OutputRoot::open(temp.path()).unwrap();
        let mut backend = FsBackend {
            root: Some(&root.dir),
            staging: None,
            overwrite: true,
            fail: Some(phase),
            fail_cleanup: false,
        };
        let error = transaction(&mut backend, &[("output".into(), b"new output")])
            .expect_err("configured filesystem fault must fail publication");
        let installed = phase == Phase::SyncParent;
        assert_eq!(
            root.read(Path::new("output")).unwrap(),
            if installed {
                b"new output"
            } else {
                b"old output"
            }
        );
        assert_eq!(
            error.committed,
            if installed {
                vec![PathBuf::from("output")]
            } else {
                vec![]
            }
        );
        assert_eq!(error.durability_uncertain, installed);
        if installed {
            assert!(
                error.to_string().contains("durability uncertain"),
                "{error}"
            );
            assert!(
                error.source.to_string().contains("injected SyncParent"),
                "{error}"
            );
        } else {
            assert_eq!(error.source.kind(), io::ErrorKind::NotFound);
        }
        let remaining: Vec<_> = std::fs::read_dir(temp.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect();
        assert_eq!(remaining, [std::ffi::OsString::from("output")]);
    }

    #[test]
    fn audit_d13_fs_rename_failure_preserves_prior_output_and_cleans_staging() {
        fs_failure(Phase::Commit);
    }

    #[test]
    fn audit_d13_fs_parent_sync_failure_reports_installed_output_and_cleans_staging() {
        fs_failure(Phase::SyncParent);
    }

    #[test]
    fn audit_d13_all_precommit_failures_preserve_every_prior_output() {
        for phase in [Phase::Write, Phase::Flush, Phase::Sync, Phase::Validate] {
            for index in 0..2 {
                let mut fs = Memory::new(Some((index, phase)));
                let error = transaction(&mut fs, &files()).unwrap_err();
                assert!(error.source.to_string().contains("injected"), "{error}");
                assert!(error.committed.is_empty());
                assert!(!error.durability_uncertain);
                assert_eq!(fs.visible, Memory::new(None).visible);
            }
        }
    }
    #[test]
    fn audit_d13_rename_failure_never_deletes_old_and_reports_prior_commits() {
        for index in 0..2 {
            let mut fs = Memory::new(Some((index, Phase::Commit)));
            let error = transaction(&mut fs, &files()).unwrap_err();
            assert!(error.source.to_string().contains("injected"), "{error}");
            assert_eq!(error.committed.len(), index);
            assert_eq!(fs.visible[Path::new("b")], b"old b");
            assert_eq!(
                fs.visible[Path::new("a")],
                if index == 0 { b"old a" } else { b"new a" }
            );
        }
    }
    #[test]
    fn audit_d13_postcommit_sync_failure_reports_visible_output_and_uncertain_durability() {
        let mut fs = Memory::new(Some((0, Phase::SyncParent)));
        let error = transaction(&mut fs, &files()).unwrap_err();
        assert_eq!(error.committed, [PathBuf::from("a")]);
        assert!(error.durability_uncertain);
        assert_eq!(fs.visible[Path::new("a")], b"new a");
        assert_eq!(fs.visible[Path::new("b")], b"old b");
    }
    #[test]
    fn audit_d13_validates_the_entire_set_before_the_first_commit() {
        let mut fs = Memory::new(None);
        transaction(&mut fs, &files()).unwrap();
        assert_eq!(fs.visible[Path::new("b")], b"new b");
        let first_commit = fs
            .order
            .iter()
            .position(|(_, p)| *p == Phase::Commit)
            .unwrap();
        let last_validate = fs
            .order
            .iter()
            .rposition(|(_, p)| *p == Phase::Validate)
            .unwrap();
        assert!(last_validate < first_commit);
    }
    #[test]
    fn audit_d35_portable_names_cannot_smuggle_extra_path_authority() {
        for path in [
            "",
            "PRN",
            "AUX",
            "CONIN$",
            "CONOUT$",
            "COM¹.txt",
            "LPT².docx",
            "a<b",
            "a>b",
            "a\"b",
            "a|b",
            "a?b",
            "a*b",
            "../escape",
            "/absolute",
            "ok/../../escape",
            "C:\\escape",
            "a\\b",
            "NUL.txt",
            "con",
            "COM1.docx",
            "LPT9",
            "file:stream",
            "trailing.",
            "trailing ",
            "a/../b",
            "a//b",
            "./a",
            "a/%2e%2e/b",
            "a/%2Ftmp",
            "a/line\n",
            "a\u{061c}b",
            "a\u{200e}b",
            "a\u{200f}b",
            "a\u{202a}b",
            "a\u{202b}b",
            "a\u{202c}b",
            "a\u{202d}b",
            "a\u{202e}b",
            "a\u{2066}b",
            "a\u{2067}b",
            "a\u{2068}b",
            "a\u{2069}b",
            "a\u{feff}b",
        ] {
            assert!(
                validate_relative(Path::new(path)).is_err(),
                "accepted {path:?}"
            );
        }
        assert!(validate_relative(Path::new(&"x".repeat(256))).is_err());
        for path in [
            "page-01.png",
            "media/0123456789abcdef.png",
            "new folder/redline.docx",
            "نام\u{200c}نامه.docx",
            "नाम\u{200d}पत्र.docx",
        ] {
            assert!(validate_relative(Path::new(path)).is_ok(), "refused {path}");
        }
    }
    #[test]
    fn staging_creation_failure_and_duplicate_names_never_commit() {
        let mut fs = Memory::new(None);
        fs.fail_stage = Some(1);
        let error = transaction(&mut fs, &files()).unwrap_err();
        assert!(error.committed.is_empty());
        assert_eq!(fs.visible, Memory::new(None).visible);
        let mut fs = Memory::new(None);
        let error = transaction(
            &mut fs,
            &[("a".into(), b"first".as_slice()), ("a".into(), b"second")],
        )
        .unwrap_err();
        assert_eq!(error.source.kind(), io::ErrorKind::InvalidInput);
        assert!(error.committed.is_empty());
        assert_eq!(fs.visible, Memory::new(None).visible);
        assert!(transaction(&mut fs, &[]).is_ok());
    }

    /// A refused set publishes nothing and leaves no staging behind.
    fn refused(dir: &Path, files: &[(PathBuf, &[u8])], overwrite: bool) {
        let error = publish_paths(files, overwrite).unwrap_err();
        assert!(
            error.source.to_string().contains("duplicate output path"),
            "{error}"
        );
        assert!(error.committed.is_empty(), "{error}");
        assert_no_partials(dir);
    }

    /// Whether `dir`'s volume treats `a` and `b` as one name.
    fn one_name(dir: &Path, a: &str, b: &str) -> bool {
        let probe = tempfile::tempdir_in(dir).unwrap();
        std::fs::write(probe.path().join(a), b"").unwrap();
        probe.path().join(b).exists()
    }

    #[test]
    fn a_parent_step_spelling_of_one_destination_publishes_nothing() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::create_dir(temp.path().join("x")).unwrap();
        let (a, stepped) = (temp.path().join("a"), temp.path().join("x/../a"));
        assert_ne!(a, stepped);
        refused(temp.path(), &[(a.clone(), b"1"), (stepped, b"2")], false);
        assert!(!a.exists(), "a refused set must not publish");
    }

    #[cfg(unix)]
    #[test]
    fn a_parent_reached_through_a_directory_symlink_is_one_destination() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::create_dir(temp.path().join("real")).unwrap();
        std::os::unix::fs::symlink("real", temp.path().join("alias")).unwrap();
        refused(
            temp.path(),
            &[
                (temp.path().join("real/x"), b"1"),
                (temp.path().join("alias/x"), b"2"),
            ],
            true,
        );
        assert!(!temp.path().join("real/x").exists());
    }

    /// The kernel resolves `jump` before `..`: `left/jump/../out` is
    /// `elsewhere/out`, not `left/out`.
    #[cfg(unix)]
    #[test]
    fn a_parent_step_through_a_symlink_follows_the_filesystem() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(temp.path().join("elsewhere/sub")).unwrap();
        std::fs::create_dir(temp.path().join("left")).unwrap();
        std::os::unix::fs::symlink(
            temp.path().join("elsewhere/sub"),
            temp.path().join("left/jump"),
        )
        .unwrap();
        refused(
            temp.path(),
            &[
                (temp.path().join("left/jump/../out"), b"1"),
                (temp.path().join("elsewhere/out"), b"2"),
            ],
            true,
        );
        // `left/out` is a different file: it publishes beside `elsewhere/out`.
        publish_paths(
            &[
                (temp.path().join("left/jump/../out"), b"1"),
                (temp.path().join("left/out"), b"2"),
            ],
            true,
        )
        .unwrap();
        assert_eq!(
            std::fs::read(temp.path().join("elsewhere/out")).unwrap(),
            b"1"
        );
        assert_eq!(std::fs::read(temp.path().join("left/out")).unwrap(), b"2");
    }

    /// Installing replaces a symlink's entry, never its referent: the link
    /// and its target are two destinations.
    #[cfg(unix)]
    #[test]
    fn a_symlink_and_its_referent_are_two_destinations() {
        let temp = tempfile::tempdir().unwrap();
        let (link, target) = (temp.path().join("link"), temp.path().join("target"));
        std::fs::write(&target, b"old").unwrap();
        std::os::unix::fs::symlink("target", &link).unwrap();
        publish_paths(
            &[(link.clone(), b"by link"), (target.clone(), b"by target")],
            true,
        )
        .unwrap();
        assert!(!std::fs::symlink_metadata(&link).unwrap().is_symlink());
        assert_eq!(std::fs::read(&link).unwrap(), b"by link");
        assert_eq!(std::fs::read(&target).unwrap(), b"by target");
    }

    /// Names one only by case are one destination exactly when the volume
    /// says so; a case-sensitive volume keeps both.
    #[test]
    fn case_follows_the_volume() {
        let temp = tempfile::tempdir().unwrap();
        let files = [
            (temp.path().join("Report.txt"), &b"1"[..]),
            (temp.path().join("report.txt"), &b"2"[..]),
        ];
        if one_name(temp.path(), "Report.txt", "report.txt") {
            refused(temp.path(), &files, false);
        } else {
            publish_paths(&files, false).unwrap();
        }
    }

    /// Composed and decomposed `é` are one name on a normalization-
    /// insensitive volume (APFS) and two elsewhere.
    #[test]
    fn unicode_normalization_follows_the_volume() {
        let temp = tempfile::tempdir().unwrap();
        let (composed, decomposed) = ("caf\u{e9}", "cafe\u{301}");
        let files = [
            (temp.path().join(composed), &b"1"[..]),
            (temp.path().join(decomposed), &b"2"[..]),
        ];
        if one_name(temp.path(), composed, decomposed) {
            refused(temp.path(), &files, false);
        } else {
            publish_paths(&files, false).unwrap();
        }
    }

    /// Distinct non-UTF-8 names stay distinct (APFS refuses them outright).
    #[cfg(target_os = "linux")]
    #[test]
    fn distinct_non_utf8_names_are_two_destinations() {
        use std::os::unix::ffi::OsStrExt;
        let temp = tempfile::tempdir().unwrap();
        let name = |byte: u8| temp.path().join(std::ffi::OsStr::from_bytes(&[b'x', byte]));
        publish_paths(&[(name(0xff), b"1"), (name(0xfe), b"2")], false).unwrap();
        assert_eq!(std::fs::read(name(0xff)).unwrap(), b"1");
        assert_eq!(std::fs::read(name(0xfe)).unwrap(), b"2");
    }

    /// An output root resolves its names from the root, whatever the
    /// process's working directory is.
    #[cfg(unix)]
    #[test]
    fn an_output_root_resolves_aliases_from_the_root() {
        let temp = tempfile::tempdir().unwrap();
        std::fs::create_dir(temp.path().join("real")).unwrap();
        std::os::unix::fs::symlink("real", temp.path().join("alias")).unwrap();
        let root = OutputRoot::open(temp.path()).unwrap();
        let error = root
            .publish(
                &[
                    (PathBuf::from("real/x"), b"1"),
                    (PathBuf::from("alias/x"), b"2"),
                ],
                true,
            )
            .unwrap_err();
        assert!(
            error.source.to_string().contains("duplicate output path"),
            "{error}"
        );
        assert!(error.committed.is_empty(), "{error}");
        assert!(!temp.path().join("real/x").exists());
        assert_no_partials(temp.path());
    }

    /// #331: `replaced_bytes` reads the entry the commit replaces through the
    /// held parent: the current bytes, `None` once it is gone, and a refusal
    /// once a symlink stands there, whatever the path names.
    #[cfg(unix)]
    #[test]
    fn replaced_bytes_reads_the_entry_the_commit_replaces() {
        let temp = tempfile::tempdir().unwrap();
        let target = temp.path().join("doc.docx");
        std::fs::write(&target, b"read").unwrap();
        let staged = StagedFile::prepare(&target, b"new", true).unwrap();
        assert_eq!(
            staged.replaced_bytes().unwrap().as_deref(),
            Some(&b"read"[..])
        );
        std::fs::write(&target, b"swapped").unwrap();
        assert_eq!(
            staged.replaced_bytes().unwrap().as_deref(),
            Some(&b"swapped"[..])
        );
        std::fs::remove_file(&target).unwrap();
        assert_eq!(staged.replaced_bytes().unwrap(), None);
        std::fs::write(temp.path().join("other"), b"read").unwrap();
        std::os::unix::fs::symlink("other", &target).unwrap();
        let error = staged.replaced_bytes().unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidInput, "{error}");
    }
}
