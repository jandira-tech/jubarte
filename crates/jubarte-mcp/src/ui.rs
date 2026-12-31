// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

//! Pinned MCP Apps resource. Decode and verify before returning any bytes.
use rmcp::{
    ErrorData,
    model::{ReadResourceResult, Resource, ResourceContents},
};
use serde_json::json;
use std::io::Read;

pub(crate) const URI: &str = "ui://jubarte/document.html";
const MIME: &str = "text/html;profile=mcp-app";
const PIN: &str = "92f46b2f1e1afaf130266f97f0532bffb891fe6a72536e47e1480e0b880b0da1";
const RAW_BYTES: u64 = 3_511_291;
const CARD: &[u8] = include_bytes!("../assets/document.html.gz");

fn meta() -> rmcp::model::MetaObject {
    json!({"ui":{"csp":{},"prefersBorder":true}})
        .as_object()
        .unwrap()
        .clone()
        .into()
}
pub(crate) fn resource() -> Resource {
    Resource::new(URI, "jubarte-document")
        .with_title("Jubarte document")
        .with_mime_type(MIME)
        .with_size(RAW_BYTES)
        .with_meta(meta())
}
fn decode(bytes: &[u8]) -> Result<String, ErrorData> {
    let failure =
        || ErrorData::internal_error("embedded UI card failed integrity verification", None);
    let mut decoded = Vec::new();
    flate2::read::GzDecoder::new(bytes)
        .take(RAW_BYTES + 1)
        .read_to_end(&mut decoded)
        .map_err(|_| failure())?;
    if decoded.len() as u64 != RAW_BYTES || jubarte_edit::inspect::source_sha256(&decoded) != PIN {
        return Err(failure());
    }
    String::from_utf8(decoded).map_err(|_| failure())
}
pub(crate) fn read() -> Result<ReadResourceResult, ErrorData> {
    Ok(ReadResourceResult::new(vec![
        ResourceContents::text(decode(CARD)?, URI)
            .with_mime_type(MIME)
            .with_meta(meta()),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mcp_ui_gzip_budget_and_header() {
        assert!(CARD.len() <= 2_097_152);
        assert_eq!(&CARD[..8], &[0x1f, 0x8b, 8, 0, 0, 0, 0, 0]);
        assert_eq!(CARD[8], 2); // gzip -9
        assert_eq!(decode(CARD).unwrap().len(), RAW_BYTES as usize);
    }
    #[test]
    fn mcp_ui_integrity_failures_are_internal() {
        use std::io::Write;
        let mut gzip = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::best());
        gzip.write_all(&vec![b'x'; RAW_BYTES as usize]).unwrap();
        for bytes in [
            b"broken".to_vec(),
            gzip.finish().unwrap(),
            CARD[..100].to_vec(),
        ] {
            assert_eq!(
                decode(&bytes).unwrap_err().code,
                rmcp::model::ErrorCode::INTERNAL_ERROR
            );
        }
    }
}
