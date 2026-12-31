// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

//! Actual stdio contract for the unchanged MCP Apps card.
use super::{Server, modern};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const URI: &str = "ui://jubarte/document.html";
const PIN: &str = "92f46b2f1e1afaf130266f97f0532bffb891fe6a72536e47e1480e0b880b0da1";

fn start(legacy: bool) -> Server {
    let mut server = Server::start();
    if legacy {
        let response = server.request(&json!({"jsonrpc":"2.0","method":"initialize","params":{
            "protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"ui-test","version":"1"}
        }}));
        assert!(response.get("error").is_none(), "{response}");
        server.send(&json!({"jsonrpc":"2.0","method":"notifications/initialized"}));
    }
    server
}
fn request(server: &mut Server, legacy: bool, method: &str, params: Value) -> Value {
    let mut message = if legacy {
        json!({"jsonrpc":"2.0","method":method,"params":{}})
    } else {
        modern(method, "2026-07-28")
    };
    let Value::Object(params) = params else {
        panic!("object parameters required")
    };
    message["params"].as_object_mut().unwrap().extend(params);
    server.request(&message)
}

#[test]
fn mcp_ui_resource_pin_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        let response = request(&mut server, legacy, "resources/read", json!({"uri":URI}));
        assert!(
            response.get("error").is_none(),
            "card resource missing: {response}"
        );
        let content = &response["result"]["contents"][0];
        assert_eq!(content["mimeType"], "text/html;profile=mcp-app");
        let bytes = content["text"].as_str().unwrap().as_bytes();
        assert_eq!(bytes.len(), 3_511_291);
        let digest: String = Sha256::digest(bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(digest, PIN);
        assert_eq!(content["_meta"]["ui"]["prefersBorder"], true);
        let list = request(&mut server, legacy, "resources/list", json!({}));
        assert!(
            list["result"]["resources"]
                .as_array()
                .unwrap()
                .iter()
                .any(|r| r["uri"] == URI && r["mimeType"] == "text/html;profile=mcp-app")
        );
        let skill = request(
            &mut server,
            legacy,
            "skills/get",
            json!({"uri":"skill://jubarte/SKILL.md"}),
        );
        assert!(!skill.to_string().contains("ui://"));
        server.eof();
    }
}

fn call(server: &mut Server, legacy: bool, name: &str, args: Value) -> Value {
    let mut params = json!({"name":name});
    params["arguments"] = args;
    let response = request(server, legacy, "tools/call", params);
    assert!(response.get("error").is_none(), "{response}");
    response["result"].clone()
}
fn letter(server: &Server) {
    std::fs::copy(
        concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/examples/adoption/08-accept-reject/original.docx"
        ),
        server._root.path().join("letter.docx"),
    )
    .unwrap();
}
#[test]
fn mcp_ui_tool_metadata_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        let list = request(&mut server, legacy, "tools/list", json!({}));
        let tools = list["result"]["tools"].as_array().unwrap();
        let find = |name| {
            tools
                .iter()
                .find(|t| t["name"] == name)
                .unwrap_or_else(|| panic!("missing {name}"))
        };
        for name in ["docx_view", "docx_read", "docx_edit_plan", "docx_compare"] {
            assert_eq!(find(name)["_meta"]["ui"]["resourceUri"], URI, "{name}");
        }
        assert_eq!(
            find("docx_view")["_meta"]["com.google.antigravity/ui"],
            json!({"entrypoints":["aux_pane","global"],"title":"Jubarte"})
        );
        for name in [
            "docx_edit_plan",
            "docx_compare",
            "docx_accept",
            "docx_reject",
            "docx_comments",
            "docx_convert",
            "docx_scrub",
        ] {
            assert_eq!(find(name)["_meta"]["ui"]["visibility"], json!(["model"]));
        }
        for name in ["docx_preview", "docx_image"] {
            assert_eq!(find(name)["_meta"]["ui"]["visibility"], json!(["app"]));
        }
        server.eof();
    }
}
#[test]
fn mcp_ui_preview_cli_views_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        letter(&server);
        let shown = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"path":"letter.docx"}),
        );
        assert_eq!(shown["structuredContent"]["path"], "letter.docx");
        assert!(
            shown["content"][0]["text"]
                .as_str()
                .unwrap()
                .contains("tracked changes")
        );
        for (view, track) in [
            ("tracked", "all"),
            ("accepted", "accept"),
            ("original", "reject"),
        ] {
            let result = call(
                &mut server,
                legacy,
                "docx_preview",
                json!({"path":"letter.docx","view":view}),
            );
            assert_eq!(result["isError"], false, "{result}");
            let data = &result["structuredContent"];
            assert_eq!(data["path"], "letter.docx");
            assert_eq!(data["name"], "letter.docx");
            assert_eq!(data["view"], view);
            assert_eq!(
                data["sha256"],
                jubarte::inspect::source_sha256(
                    &std::fs::read(server._root.path().join("letter.docx")).unwrap()
                )
            );
            assert_eq!(
                data["counts"],
                json!({"inserted":0,"deleted":0,"moved":0,"formatted":0})
            );
            assert_eq!(data["revision_kinds"], json!({}));
            assert_eq!(data["warnings"], json!([]));
            let output = std::process::Command::new(env!("CARGO_BIN_EXE_jubarte"))
                .current_dir(server._root.path())
                .args([
                    "read",
                    "letter.docx",
                    "--no-page-markers",
                    "--track-changes",
                    track,
                ])
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
            assert_eq!(data["markdown"], String::from_utf8(output.stdout).unwrap());
        }
        server.eof();
    }
}
#[test]
fn mcp_ui_listing_budgets_and_confinement_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        let empty = call(&mut server, legacy, "docx_view", json!({}));
        assert_eq!(empty["structuredContent"]["files"], json!([]));
        assert_eq!(empty["structuredContent"]["truncated"], false);
        letter(&server);
        std::fs::create_dir(server._root.path().join("nested")).unwrap();
        std::fs::write(server._root.path().join("nested/UPPER.DOCX"), b"doc").unwrap();
        std::fs::write(server._root.path().join("~$lock.docx"), b"doc").unwrap();
        std::fs::create_dir(server._root.path().join(".hidden")).unwrap();
        std::fs::write(server._root.path().join(".hidden/secret.docx"), b"doc").unwrap();
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("letter.docx", server._root.path().join("alias.docx"))
                .unwrap();
            std::os::unix::fs::symlink(server._root.path(), server._root.path().join("loop"))
                .unwrap();
        }
        let result = call(&mut server, legacy, "docx_view", json!({"path":""}));
        let data = &result["structuredContent"];
        let files = data["files"].as_array().unwrap();
        assert_eq!(
            files
                .iter()
                .map(|f| f["path"].as_str().unwrap())
                .collect::<Vec<_>>(),
            ["letter.docx", "nested/UPPER.DOCX"]
        );
        assert!(files[0]["size"].as_u64().unwrap() > 0);
        assert!(files[0]["modified"].as_str().unwrap().ends_with('Z'));
        assert_eq!(data["truncated"], false);
        for n in 0..205 {
            std::fs::write(server._root.path().join(format!("file{n}.docx")), b"doc").unwrap();
        }
        let result = call(&mut server, legacy, "docx_view", json!({}));
        assert_eq!(
            result["structuredContent"]["files"]
                .as_array()
                .unwrap()
                .len(),
            200
        );
        assert_eq!(result["structuredContent"]["truncated"], true);
        let result = call(
            &mut server,
            legacy,
            "docx_preview",
            json!({"path":"../escape.docx"}),
        );
        assert_eq!(result["isError"], true);
        assert_eq!(result["structuredContent"]["code"], "PATH_REFUSED");
        server.eof();
    }
}

#[test]
fn mcp_ui_listing_breadth_first_cap_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        let mut expected = Vec::new();
        for folder in 0..30 {
            let parent = format!("folder{folder:02}");
            std::fs::create_dir_all(server._root.path().join(format!("{parent}/nested"))).unwrap();
            let shallow = format!("{parent}/shallow.docx");
            std::fs::write(server._root.path().join(&shallow), b"doc").unwrap();
            expected.push(shallow);
            for file in 0..10 {
                let deep = format!("{parent}/nested/file{file:02}.docx");
                std::fs::write(server._root.path().join(&deep), b"doc").unwrap();
                // All 30 shallow files precede the first 17 batches of 10.
                if folder < 17 {
                    expected.push(deep);
                }
            }
        }
        expected.sort();
        let result = call(&mut server, legacy, "docx_view", json!({}));
        let data = &result["structuredContent"];
        let paths: Vec<_> = data["files"]
            .as_array()
            .unwrap()
            .iter()
            .map(|file| file["path"].as_str().unwrap())
            .collect();
        assert_eq!(paths.len(), 200);
        assert_eq!(
            paths, expected,
            "breadth-first selection, sorted for display"
        );
        assert_eq!(data["truncated"], true);
        server.eof();
    }
}

#[test]
fn mcp_ui_listing_exact_cap_stops_before_unvisited_folders() {
    for legacy in [false, true] {
        for folder in [None, Some("a-empty"), Some("z-empty")] {
            let mut server = start(legacy);
            for file in 0..200 {
                std::fs::write(
                    server._root.path().join(format!("file{file:03}.docx")),
                    b"doc",
                )
                .unwrap();
            }
            // Neither irrelevant files nor skipped folders imply truncation.
            std::fs::write(server._root.path().join("z-not-a-document.txt"), b"").unwrap();
            std::fs::create_dir(server._root.path().join(".hidden")).unwrap();
            if let Some(folder) = folder {
                std::fs::create_dir(server._root.path().join(folder)).unwrap();
            }
            let result = call(&mut server, legacy, "docx_view", json!({}));
            assert_eq!(
                result["structuredContent"]["files"]
                    .as_array()
                    .unwrap()
                    .len(),
                200
            );
            assert_eq!(
                result["structuredContent"]["truncated"],
                folder.is_some(),
                "the cap must leave {folder:?} unvisited"
            );
            server.eof();
        }
    }
}

#[test]
fn mcp_ui_image_round_trip_and_stale_both_protocols() {
    use base64::Engine;
    let png = base64::engine::general_purpose::STANDARD.decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6xkAAAAASUVORK5CYII=").unwrap();
    for legacy in [false, true] {
        let mut server = start(legacy);
        let loader = |_: &str| Some(png.clone());
        let bytes = jubarte::markdown::markdown_to_docx(
            "![dot](dot.png)",
            &jubarte::markdown::DocxOptions {
                images: Some(&loader),
                ..Default::default()
            },
        )
        .unwrap()
        .docx;
        std::fs::write(server._root.path().join("image.docx"), &bytes).unwrap();
        let preview = call(
            &mut server,
            legacy,
            "docx_preview",
            json!({"path":"image.docx"}),
        );
        let data = &preview["structuredContent"];
        let markdown = data["markdown"].as_str().unwrap();
        assert!(markdown.contains("<image/png, 0 KB, 1x1 px>"), "{markdown}");
        assert!(!markdown.contains("base64,"));
        let definition = markdown
            .lines()
            .find(|l| l.contains("]: <image/png,"))
            .unwrap();
        let id = definition
            .split("]: ")
            .next()
            .unwrap()
            .trim_start_matches('[');
        let result = call(
            &mut server,
            legacy,
            "docx_image",
            json!({"path":"image.docx","id":id,"sha256":data["sha256"]}),
        );
        let image = result["content"]
            .as_array()
            .unwrap()
            .iter()
            .find(|c| c["type"] == "image")
            .unwrap();
        assert_eq!(image["mimeType"], "image/png");
        assert_eq!(
            base64::engine::general_purpose::STANDARD
                .decode(image["data"].as_str().unwrap())
                .unwrap(),
            png
        );
        for (args, code) in [
            (
                json!({"path":"image.docx","id":id,"sha256":"stale"}),
                "STALE_SOURCE",
            ),
            (json!({"path":"image.docx","id":"missing"}), "NOT_FOUND"),
        ] {
            let error = call(&mut server, legacy, "docx_image", args);
            assert_eq!(error["isError"], true, "{error}");
            assert_eq!(error["structuredContent"]["code"], code);
        }
        server.eof();
    }
}

#[cfg(unix)]
fn assert_external_document_symlink_refused(tool: &str) {
    use base64::Engine;
    const SECRET: &str = "OUTSIDE-DOCX-SECRET-251";
    const PNG: &str = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6xkAAAAASUVORK5CYII=";
    let png = base64::engine::general_purpose::STANDARD
        .decode(PNG)
        .unwrap();
    let loader = |_: &str| Some(png.clone());
    let bytes = jubarte::markdown::markdown_to_docx(
        &format!("{SECRET}\n\n![secret](secret.png)"),
        &jubarte::markdown::DocxOptions {
            images: Some(&loader),
            ..Default::default()
        },
    )
    .unwrap()
    .docx;
    for legacy in [false, true] {
        let outside = tempfile::tempdir().unwrap();
        let secret = outside.path().join("secret.docx");
        std::fs::write(&secret, &bytes).unwrap();
        let mut server = start(legacy);
        std::fs::write(server._root.path().join("control.docx"), &bytes).unwrap();
        std::os::unix::fs::symlink(&secret, server._root.path().join("link.docx")).unwrap();
        let preview = call(
            &mut server,
            legacy,
            "docx_preview",
            json!({"path":"control.docx"}),
        );
        assert_eq!(preview["isError"], false, "{preview}");
        let markdown = preview["structuredContent"]["markdown"].as_str().unwrap();
        assert!(markdown.contains(SECRET));
        let id = markdown
            .lines()
            .find_map(|line| line.split_once("]: <image/png,"))
            .unwrap()
            .0
            .trim_start_matches('[');
        let mut args = match tool {
            "docx_read" => json!({"file":"control.docx"}),
            "docx_image" => json!({"path":"control.docx","id":id}),
            "docx_preview" => json!({"path":"control.docx"}),
            _ => panic!("unexpected tool"),
        };
        // A valid in-root control proves the refusal is about the path, not
        // invalid input bytes, the image id, or a malformed tool request.
        let control = call(&mut server, legacy, tool, args.clone());
        assert_eq!(control["isError"], false, "{tool}: {control}");
        if tool == "docx_image" {
            assert_eq!(control["content"][0]["data"], PNG);
        } else {
            assert!(control.to_string().contains(SECRET));
        }
        args[if tool == "docx_read" { "file" } else { "path" }] = json!("link.docx");
        let result = call(&mut server, legacy, tool, args);
        assert_eq!(result["isError"], true, "{tool}: {result}");
        assert_eq!(
            result["structuredContent"]["code"], "PATH_REFUSED",
            "{result}"
        );
        let wire = result.to_string();
        assert!(!wire.contains(SECRET), "outside document text leaked");
        assert!(!wire.contains(PNG), "outside image bytes leaked");
        assert!(
            result["content"]
                .as_array()
                .unwrap()
                .iter()
                .all(|c| c["type"] == "text")
        );
        server.eof();
    }
}

#[cfg(unix)]
#[test]
fn mcp_ui_external_symlink_preview_refused() {
    assert_external_document_symlink_refused("docx_preview");
}

#[cfg(unix)]
#[test]
fn mcp_ui_external_symlink_image_refused() {
    assert_external_document_symlink_refused("docx_image");
}

#[cfg(unix)]
#[test]
fn mcp_ui_external_symlink_read_refused() {
    assert_external_document_symlink_refused("docx_read");
}

#[test]
fn mcp_ui_discovery_declares_apps() {
    let mut server = start(false);
    let discovery = request(&mut server, false, "server/discover", json!({}));
    assert_eq!(
        discovery["result"]["capabilities"]["extensions"]["io.modelcontextprotocol/ui"]["mimeTypes"],
        json!(["text/html;profile=mcp-app"])
    );
    server.eof();
}

/// How long the server may take to read a 2 MiB document into its view
/// before it can refuse it as too large. A debug build reads one in about
/// 40 s on a loaded machine and took over 60 s on CI's MSRV job (run
/// 48685640862); these tests check the budget, not the speed.
const LARGE_DOCUMENT_DEADLINE: std::time::Duration = std::time::Duration::from_secs(300);

#[test]
fn mcp_ui_preview_and_image_limits() {
    use base64::Engine;
    let mut server = start(false);
    server.response_timeout = LARGE_DOCUMENT_DEADLINE;
    let large =
        jubarte::markdown::markdown_to_docx(&"x".repeat(2 * 1024 * 1024), &Default::default())
            .unwrap()
            .docx;
    std::fs::write(server._root.path().join("large.docx"), large).unwrap();
    let result = call(
        &mut server,
        false,
        "docx_preview",
        json!({"path":"large.docx"}),
    );
    assert_eq!(result["structuredContent"]["code"], "TOO_LARGE", "{result}");
    assert_eq!(result["isError"], true);
    let mut png = base64::engine::general_purpose::STANDARD.decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6xkAAAAASUVORK5CYII=").unwrap();
    png.resize(8 * 1024 * 1024 + 1, 0);
    let loader = |_: &str| Some(png.clone());
    let doc = jubarte::markdown::markdown_to_docx(
        "![large](large.png)",
        &jubarte::markdown::DocxOptions {
            images: Some(&loader),
            ..Default::default()
        },
    )
    .unwrap()
    .docx;
    std::fs::write(server._root.path().join("image.docx"), doc).unwrap();
    let preview = call(
        &mut server,
        false,
        "docx_preview",
        json!({"path":"image.docx"}),
    );
    assert_eq!(preview["isError"], false, "{preview}");
    let markdown = preview["structuredContent"]["markdown"].as_str().unwrap();
    let definition = markdown
        .lines()
        .find(|l| l.contains("]: <image/png,"))
        .unwrap();
    let id = definition
        .split("]: ")
        .next()
        .unwrap()
        .trim_start_matches('[');
    let result = call(
        &mut server,
        false,
        "docx_image",
        json!({"path":"image.docx","id":id}),
    );
    assert_eq!(result["structuredContent"]["code"], "TOO_LARGE");
    assert_eq!(result["isError"], true);
    server.eof();
}
#[test]
fn mcp_ui_listing_depth_visit_limits_and_escape() {
    let mut server = start(false);
    let mut path = server._root.path().to_path_buf();
    for _ in 0..7 {
        path.push("d");
        std::fs::create_dir(&path).unwrap();
    }
    std::fs::write(path.join("deep.docx"), b"doc").unwrap();
    let result = call(&mut server, false, "docx_view", json!({}));
    assert_eq!(result["structuredContent"]["files"], json!([]));
    assert_eq!(result["structuredContent"]["truncated"], true);
    server.eof();
    // The visit cap alone, on a fresh root with no deep tree: the hidden
    // files are skipped, so only the cap can say `truncated` (review of
    // #327, CodeRabbit).
    let mut server = start(false);
    for n in 0..5_001 {
        std::fs::write(server._root.path().join(format!(".hidden{n}")), b"").unwrap();
    }
    let result = call(&mut server, false, "docx_view", json!({}));
    assert_eq!(result["structuredContent"]["files"], json!([]));
    assert_eq!(result["structuredContent"]["truncated"], true);
    server.eof();
    #[cfg(unix)]
    {
        let outside = tempfile::tempdir().unwrap();
        std::fs::write(outside.path().join("secret.docx"), b"doc").unwrap();
        let mut server = start(false);
        std::os::unix::fs::symlink(outside.path(), server._root.path().join("escape")).unwrap();
        let result = call(&mut server, false, "docx_view", json!({}));
        assert_eq!(result["structuredContent"]["files"], json!([]));
        assert_eq!(result["structuredContent"]["truncated"], false);
        server.eof();
    }
}
#[test]
fn mcp_ui_revision_counts_and_projections() {
    let mut server = start(false);
    let doc = jubarte::markdown::markdown_to_docx(
        "Due in {~~30~>45~~} days.\n\n{++Added++}\n\n{--Gone--}",
        &Default::default(),
    )
    .unwrap()
    .docx;
    std::fs::write(server._root.path().join("changes.docx"), doc).unwrap();
    for (view, track) in [
        ("tracked", "all"),
        ("accepted", "accept"),
        ("original", "reject"),
    ] {
        let result = call(
            &mut server,
            false,
            "docx_preview",
            json!({"path":"changes.docx","view":view}),
        );
        let data = &result["structuredContent"];
        assert_eq!(
            data["counts"],
            json!({"inserted":2,"deleted":2,"moved":0,"formatted":0})
        );
        let output = std::process::Command::new(env!("CARGO_BIN_EXE_jubarte"))
            .current_dir(server._root.path())
            .args([
                "read",
                "changes.docx",
                "--no-page-markers",
                "--track-changes",
                track,
            ])
            .output()
            .unwrap();
        assert!(output.status.success());
        assert_eq!(data["markdown"], String::from_utf8(output.stdout).unwrap());
    }
    server.eof();
}

#[test]
fn mcp_ui_view_carries_read_markup_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        letter(&server);
        let read = call(
            &mut server,
            legacy,
            "docx_read",
            json!({"file":"letter.docx"}),
        );
        let shown = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"path":"letter.docx"}),
        );
        assert_eq!(shown["isError"], false, "{shown}");
        let markup = read["structuredContent"]["data"]["markdown"]
            .as_str()
            .or_else(|| read["structuredContent"]["markdown"].as_str())
            .expect("docx_read markup");
        assert!(
            shown["content"]
                .as_array()
                .unwrap()
                .iter()
                .any(|c| c["text"].as_str().is_some_and(|s| s.contains(markup))),
            "docx_view must carry docx_read markup"
        );
        assert!(
            shown["content"]
                .as_array()
                .unwrap()
                .iter()
                .all(|c| c["type"] == "text"),
            "rendering is opt-in"
        );
        server.eof();
    }
}

#[test]
fn mcp_ui_view_multiple_documents_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        for (path, text) in [
            ("a.docx", "First document"),
            ("b.docx", "Second document"),
            ("c.docx", "Third document"),
        ] {
            let bytes = jubarte::markdown::markdown_to_docx(text, &Default::default())
                .unwrap()
                .docx;
            std::fs::write(server._root.path().join(path), bytes).unwrap();
        }
        let shown = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"paths":["a.docx","b.docx","c.docx"]}),
        );
        assert_eq!(shown["isError"], false, "{shown}");
        assert_eq!(
            shown["structuredContent"]["paths"],
            json!(["a.docx", "b.docx", "c.docx"])
        );
        for path in ["a.docx", "b.docx", "c.docx"] {
            let read = call(&mut server, legacy, "docx_read", json!({"file":path}));
            let markup = read["structuredContent"]["data"]["markdown"]
                .as_str()
                .unwrap();
            assert!(
                shown["content"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|c| c["text"].as_str().is_some_and(|s| s.contains(markup)))
            );
        }
        for args in [
            json!({"paths":[]}),
            json!({"paths":["a.docx","b.docx","c.docx","a.docx"]}),
            json!({"paths":["a.docx"],"path":"b.docx"}),
            json!({"paths":[""]}),
        ] {
            let result = call(&mut server, legacy, "docx_view", args);
            assert_eq!(
                result["structuredContent"]["code"], "INVALID_ARGUMENT",
                "{result}"
            );
        }
        let refused = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"paths":["a.docx","../secret.docx"]}),
        );
        assert_eq!(refused["structuredContent"]["code"], "PATH_REFUSED");
        assert!(!refused.to_string().contains("First document"));
        server.eof();
    }
}

#[cfg(feature = "embedded-fonts")]
#[test]
fn mcp_ui_view_png_is_word_render_both_protocols() {
    use base64::Engine;
    for legacy in [false, true] {
        let mut server = start(legacy);
        let bytes = jubarte::markdown::markdown_to_docx(
            "{--Old--}{++New++} agreement",
            &Default::default(),
        )
        .unwrap()
        .docx;
        std::fs::write(server._root.path().join("changes.docx"), &bytes).unwrap();
        let result = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"path":"changes.docx","pages":[1],"dpi":72}),
        );
        assert_eq!(result["isError"], false, "{result}");
        assert!(
            result["content"][0]["text"]
                .as_str()
                .unwrap()
                .contains("agreement")
        );
        let image = result["content"]
            .as_array()
            .unwrap()
            .iter()
            .find(|c| c["type"] == "image")
            .expect("requested PNG");
        assert_eq!(image["mimeType"], "image/png");
        let png = base64::engine::general_purpose::STANDARD
            .decode(image["data"].as_str().unwrap())
            .unwrap();
        // The reference renders in a separate process under the server's
        // font environment (host fonts off, the same empty font folder), so
        // only the revision style can differ (#272).
        let root = server._root.path();
        let reference = root.join("reference.png");
        let status = std::process::Command::new(env!("CARGO_BIN_EXE_jubarte"))
            .arg("convert")
            .arg(root.join("changes.docx"))
            .args(["--revisions", "word", "--dpi", "72", "--pages", "1", "-o"])
            .arg(&reference)
            .env("JUBARTE_FONT_INDEX", "off")
            .env("JUBARTE_SYSTEM_FONTS", "off")
            .env("JUBARTE_FONT_DIR", root.join("fonts"))
            .status()
            .unwrap();
        assert!(status.success());
        let expected = std::fs::read(root.join("reference-page-01.png")).unwrap();
        assert_eq!(png, expected, "the image must use Word revisions");
        assert_eq!(result["structuredContent"]["rendered_pages"], json!([1]));
        server.eof();
    }
}

#[test]
fn mcp_ui_view_render_arguments_are_bounded() {
    let mut server = start(false);
    letter(&server);
    request(&mut server, false, "tools/list", json!({})); // startup creates its private staging directory
    // A set: `read_dir` promises no order (review of #327, CodeRabbit).
    let before: std::collections::BTreeSet<_> = std::fs::read_dir(server._root.path())
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    for args in [
        json!({"path":"letter.docx","pages":[]}),
        json!({"path":"letter.docx","pages":[0]}),
        json!({"path":"letter.docx","pages":[1,2,3,4,5,6]}),
        json!({"path":"letter.docx","pages":[1],"dpi":0}),
        json!({"path":"letter.docx","pages":[1],"dpi":151}),
        json!({"path":"letter.docx","dpi":72}),
        json!({"pages":[1]}),
    ] {
        let result = call(&mut server, false, "docx_view", args);
        assert_eq!(result["isError"], true, "{result}");
        assert_eq!(result["structuredContent"]["code"], "INVALID_ARGUMENT");
    }
    // A page past the last is known only once the document is laid out;
    // the slim harness has no face to lay it out with (review of #327).
    #[cfg(feature = "embedded-fonts")]
    {
        let result = call(
            &mut server,
            false,
            "docx_view",
            json!({"path":"letter.docx","pages":[999]}),
        );
        assert_eq!(
            result["structuredContent"]["code"], "INVALID_ARGUMENT",
            "{result}"
        );
    }
    let after: std::collections::BTreeSet<_> = std::fs::read_dir(server._root.path())
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    assert_eq!(after, before, "view never writes files");
    server.eof();
}

#[test]
fn mcp_ui_view_markup_budget() {
    let mut server = start(false);
    server.response_timeout = LARGE_DOCUMENT_DEADLINE;
    let bytes =
        jubarte::markdown::markdown_to_docx(&"x".repeat(2 * 1024 * 1024), &Default::default())
            .unwrap()
            .docx;
    std::fs::write(server._root.path().join("large.docx"), bytes).unwrap();
    let result = call(
        &mut server,
        false,
        "docx_view",
        json!({"path":"large.docx"}),
    );
    assert_eq!(result["structuredContent"]["code"], "TOO_LARGE");
    server.eof();
}

#[cfg(not(feature = "embedded-fonts"))]
#[test]
fn mcp_ui_view_font_unavailable_preserves_markup() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        letter(&server);
        let result = call(
            &mut server,
            legacy,
            "docx_view",
            json!({"path":"letter.docx","pages":[1]}),
        );
        assert_eq!(result["isError"], false, "{result}");
        assert_eq!(
            result["structuredContent"]["render_error"]["code"],
            "FONT_UNAVAILABLE"
        );
        assert_eq!(result["structuredContent"]["rendered_pages"], json!([]));
        assert!(
            result["content"][0]["text"]
                .as_str()
                .unwrap()
                .contains("<!-- p")
        );
        assert!(
            result["content"]
                .as_array()
                .unwrap()
                .iter()
                .all(|c| c["type"] == "text")
        );
        server.eof();
    }
}

#[test]
fn mcp_ui_view_schema_describes_path_choice() {
    let mut server = start(false);
    let result = request(&mut server, false, "tools/list", json!({}));
    let tool = result["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .find(|tool| tool["name"] == "docx_view")
        .unwrap();
    let schema = jsonschema::validator_for(&tool["inputSchema"]).unwrap();
    for args in [
        json!({}),
        json!({"path":"a.docx"}),
        json!({"paths":["a.docx","b.docx","c.docx"]}),
        json!({"path":"a.docx","pages":[1]}),
        json!({"paths":["a.docx"],"pages":[1]}),
    ] {
        assert!(schema.is_valid(&args), "{args}");
    }
    for args in [
        json!({"path":"a.docx","paths":["b.docx"]}),
        json!({"paths":[]}),
        json!({"paths":["a","b","c","d"]}),
        json!({"path":"a.docx","dpi":96}),
        // Pages need a document to render (review of #327, CodeRabbit).
        json!({"pages":[1]}),
        json!({"path":"","pages":[1]}),
    ] {
        assert!(!schema.is_valid(&args), "schema should refuse {args}");
    }
    server.eof();
}

#[test]
fn mcp_ui_view_total_page_limit_both_protocols() {
    for legacy in [false, true] {
        let mut server = start(legacy);
        // Nonexistent paths prove the aggregate limit is checked before any I/O.
        for args in [
            json!({"paths":["a.docx","b.docx"],"pages":[1,2,3]}),
            json!({"paths":["a.docx","b.docx","c.docx"],"pages":[1,2]}),
        ] {
            let result = call(&mut server, legacy, "docx_view", args);
            assert_eq!(
                result["structuredContent"]["code"], "INVALID_ARGUMENT",
                "{result}"
            );
        }
        server.eof();
    }
}

#[test]
fn mcp_ui_view_schema_enforces_total_page_limit() {
    let mut server = start(false);
    let listed = request(&mut server, false, "tools/list", json!({}));
    let tool = listed["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["name"] == "docx_view")
        .unwrap();
    let schema = jsonschema::validator_for(&tool["inputSchema"]).unwrap();
    for args in [
        json!({"path":"a.docx","pages":[1,2,3,4,5]}),
        json!({"paths":["a.docx"],"pages":[1,2,3,4,5]}),
        json!({"paths":["a.docx","b.docx"],"pages":[1,2]}),
        json!({"paths":["a.docx","b.docx","c.docx"],"pages":[1]}),
    ] {
        assert!(schema.is_valid(&args), "{args}");
    }
    for args in [
        json!({"path":"a.docx","pages":[1,2,3,4,5,6]}),
        json!({"paths":["a.docx","b.docx"],"pages":[1,2,3]}),
        json!({"paths":["a.docx","b.docx","c.docx"],"pages":[1,2]}),
    ] {
        assert!(!schema.is_valid(&args), "{args}");
    }
    server.eof();
}

#[cfg(feature = "embedded-fonts")]
#[test]
fn mcp_ui_view_renders_five_pages_at_the_boundary() {
    let mut server = start(false);
    let text = "A paragraph with enough text to span many pages.\n\n".repeat(500);
    let bytes = jubarte::markdown::markdown_to_docx(&text, &Default::default())
        .unwrap()
        .docx;
    std::fs::write(server._root.path().join("long.docx"), bytes).unwrap();
    let result = call(
        &mut server,
        false,
        "docx_view",
        json!({"path":"long.docx","pages":[1,2,3,4,5],"dpi":18}),
    );
    assert_eq!(result["isError"], false, "{result}");
    assert_eq!(
        result["structuredContent"]["rendered_pages"],
        json!([1, 2, 3, 4, 5])
    );
    assert_eq!(
        result["content"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|c| c["type"] == "image")
            .count(),
        5
    );
    server.eof();
}

// Review of #291 (CodeAnt): a root the server cannot list is an error,
// not an empty, untruncated list.
#[cfg(unix)]
fn unlistable_root_is_an_error(legacy: bool) {
    use std::os::unix::fs::PermissionsExt;
    /// Gives the root its mode back however the test leaves.
    struct Restore(std::path::PathBuf);
    impl Drop for Restore {
        fn drop(&mut self) {
            let _ = std::fs::set_permissions(&self.0, std::fs::Permissions::from_mode(0o700));
        }
    }
    let mut server = start(legacy);
    letter(&server);
    // The server has opened its root once it has answered.
    let listed = call(&mut server, legacy, "docx_view", json!({}));
    assert_eq!(
        listed["structuredContent"]["files"][0]["path"],
        "letter.docx"
    );
    let root = Restore(server._root.path().to_path_buf());
    std::fs::set_permissions(&root.0, std::fs::Permissions::from_mode(0o000)).unwrap();
    // A process that ignores directory modes (root, CAP_DAC_READ_SEARCH)
    // still lists it, and so would the server: nothing to test there
    // (review of #327, CodeRabbit).
    if std::fs::read_dir(&root.0).is_ok() {
        eprintln!("skipped: mode 000 does not stop this process listing a folder");
        drop(root);
        server.eof();
        return;
    }
    let result = call(&mut server, legacy, "docx_view", json!({}));
    drop(root);
    assert_eq!(result["isError"], true, "{result}");
}

#[cfg(unix)]
#[test]
fn mcp_ui_modern_unlistable_root_is_an_error() {
    unlistable_root_is_an_error(false);
}

#[cfg(unix)]
#[test]
fn mcp_ui_legacy_unlistable_root_is_an_error() {
    unlistable_root_is_an_error(true);
}
