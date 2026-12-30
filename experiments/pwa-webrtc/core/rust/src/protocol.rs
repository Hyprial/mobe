use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{bail, Result};
use ed25519_dalek::{Signer, SigningKey, VerifyingKey};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};

pub const MAX_SIGNAL: usize = 64 * 1024;
pub const MAX_DC_MESSAGE: usize = 16 * 1024;
pub const MAX_FRAME: usize = 8 * 1024 * 1024 + 1;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(non_snake_case)]
pub struct Envelope {
    pub kind: String,
    pub mode: String,
    pub session: String,
    pub epoch: u64,
    pub target: String,
    pub browserKey: String,
    pub hostKey: String,
    pub browserNonce: String,
    pub hostNonce: String,
    pub expires: u64,
    pub prior: String,
    pub sdp: String,
    pub signature: String,
}

impl Envelope {
    pub fn unsigned(
        kind: &str,
        mode: &str,
        session: &str,
        epoch: u64,
        target: &str,
        browser_key: &str,
        host_key: &str,
        browser_nonce: &str,
        host_nonce: &str,
        expires: u64,
        prior: String,
        sdp: String,
    ) -> Self {
        Self {
            kind: kind.to_owned(),
            mode: mode.to_owned(),
            session: session.to_owned(),
            epoch,
            target: target.to_owned(),
            browserKey: browser_key.to_owned(),
            hostKey: host_key.to_owned(),
            browserNonce: browser_nonce.to_owned(),
            hostNonce: host_nonce.to_owned(),
            expires,
            prior,
            sdp,
            signature: String::new(),
        }
    }

    pub fn transcript(&self) -> Result<Vec<u8>> {
        Ok(serde_json::to_vec(&json!([
            "pwa-rtc-v1",
            self.kind,
            self.mode,
            self.session,
            self.epoch,
            self.target,
            self.browserKey,
            self.hostKey,
            self.browserNonce,
            self.hostNonce,
            self.expires,
            self.prior,
            digest(&self.sdp),
        ]))?)
    }

    pub fn sign(mut self, key: &SigningKey) -> Result<Self> {
        self.signature = String::new();
        let transcript = self.transcript()?;
        self.signature = hex::encode(key.sign(&transcript).to_bytes());
        Ok(self)
    }

    pub fn verify(
        &self,
        browser_key: &VerifyingKey,
        target: &str,
        expected_browser_key: &str,
        expected_host_key: &str,
    ) -> Result<()> {
        self.validate_fields()?;
        if self.target != target
            || self.browserKey != expected_browser_key
            || self.hostKey != expected_host_key
        {
            bail!("identity mismatch");
        }
        let now = now_ms()?;
        if self.expires <= now || self.expires > now + 60_000 {
            bail!("invalid expiry");
        }
        if !is_lower_hex(&self.signature, 64) {
            bail!("invalid signature encoding");
        }
        let signature_bytes = hex::decode(&self.signature)?;
        let signature = ed25519_dalek::Signature::from_slice(&signature_bytes)?;
        browser_key.verify_strict(&self.transcript()?, &signature)?;
        Ok(())
    }

    pub fn validate_fields(&self) -> Result<()> {
        if !["hello", "challenge", "offer", "answer"].contains(&self.kind.as_str())
            || !["new", "restart"].contains(&self.mode.as_str())
            || self.epoch == 0
            || self.epoch > 9_007_199_254_740_991
            || self.expires == 0
            || self.expires > 9_007_199_254_740_991
            || !is_lower_hex(&self.session, 16)
        {
            bail!("invalid envelope");
        }
        for value in [
            &self.kind,
            &self.mode,
            &self.session,
            &self.target,
            &self.browserKey,
            &self.hostKey,
            &self.browserNonce,
            &self.hostNonce,
            &self.prior,
            &self.signature,
        ] {
            if value.len() > 256 {
                bail!("oversized field");
            }
        }
        if self.sdp.len() > 48 * 1024 {
            bail!("oversized SDP");
        }
        if ["offer", "answer"].contains(&self.kind.as_str()) {
            fingerprint(&self.sdp)?;
        } else if !self.sdp.is_empty() {
            bail!("unexpected SDP");
        }
        Ok(())
    }
}

pub fn digest(value: &str) -> String {
    hex::encode(Sha256::digest(value.as_bytes()))
}

pub fn is_lower_hex(value: &str, bytes: usize) -> bool {
    value.len() == bytes * 2
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

pub fn now_ms() -> Result<u64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_millis()
        .try_into()?)
}

pub fn fingerprint(sdp: &str) -> Result<String> {
    let mut found = None;
    for line in sdp.lines() {
        let lower = line.to_ascii_lowercase();
        if !lower.starts_with("a=fingerprint:") {
            continue;
        }
        if found.is_some() {
            bail!("ambiguous fingerprint");
        }
        let value = line["a=fingerprint:".len()..].trim_end_matches('\r');
        let Some((algorithm, fingerprint)) = value.split_once(' ') else {
            bail!("invalid fingerprint");
        };
        if !algorithm.eq_ignore_ascii_case("sha-256") || !valid_fingerprint(fingerprint) {
            bail!("invalid fingerprint");
        }
        found = Some(fingerprint.to_ascii_lowercase());
    }
    found.ok_or_else(|| anyhow::anyhow!("missing fingerprint"))
}

fn valid_fingerprint(value: &str) -> bool {
    let parts = value.split(':').collect::<Vec<_>>();
    parts.len() == 32
        && parts
            .iter()
            .all(|part| part.len() == 2 && part.bytes().all(|byte| byte.is_ascii_hexdigit()))
}

#[derive(Default)]
pub struct FrameDecoder {
    header: [u8; 4],
    header_len: usize,
    frame: Option<Vec<u8>>,
    offset: usize,
}

impl FrameDecoder {
    pub fn partial(&self) -> bool {
        self.header_len != 0 || self.frame.is_some()
    }

    pub fn push(&mut self, mut chunk: &[u8]) -> Result<Vec<Vec<u8>>> {
        if chunk.is_empty() || chunk.len() > MAX_DC_MESSAGE {
            bail!("invalid chunk");
        }
        let mut frames = Vec::new();
        while !chunk.is_empty() {
            if self.frame.is_none() {
                let count = (4 - self.header_len).min(chunk.len());
                self.header[self.header_len..self.header_len + count]
                    .copy_from_slice(&chunk[..count]);
                self.header_len += count;
                chunk = &chunk[count..];
                if self.header_len < 4 {
                    continue;
                }
                let length = u32::from_be_bytes(self.header) as usize;
                if length == 0 || length > MAX_FRAME {
                    bail!("invalid frame length");
                }
                self.frame = Some(vec![0; length]);
                self.offset = 0;
                self.header_len = 0;
            }
            let frame = self.frame.as_mut().expect("frame initialized");
            let count = (frame.len() - self.offset).min(chunk.len());
            frame[self.offset..self.offset + count].copy_from_slice(&chunk[..count]);
            self.offset += count;
            chunk = &chunk[count..];
            if self.offset == frame.len() {
                frames.push(self.frame.take().expect("complete frame"));
                self.offset = 0;
            }
        }
        Ok(frames)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn envelope() -> Envelope {
        Envelope::unsigned(
            "hello",
            "new",
            "00112233445566778899aabbccddeeff",
            1,
            "synthetic-host",
            "aa",
            "bb",
            "00112233445566778899aabbccddeeff",
            "",
            1_800_000_000_000,
            String::new(),
            String::new(),
        )
    }

    #[test]
    fn transcript_has_exact_array_shape() {
        let packet = envelope();
        let value: serde_json::Value =
            serde_json::from_slice(&packet.transcript().unwrap()).unwrap();
        let array = value.as_array().unwrap();
        assert_eq!(array.len(), 13);
        assert_eq!(array[0], "pwa-rtc-v1");
        assert_eq!(array[4], 1);
        assert_eq!(array[10], 1_800_000_000_000u64);
        assert_eq!(array[12], digest(""));
    }

    #[test]
    fn signature_round_trip_and_tamper_detection() {
        let key = SigningKey::from_bytes(&[7; 32]);
        let verifying = key.verifying_key();
        let mut packet = envelope();
        packet.browserKey = hex::encode(verifying.to_bytes());
        packet.hostKey = packet.browserKey.clone();
        packet.expires = now_ms().unwrap() + 30_000;
        let signed = packet.sign(&key).unwrap();
        signed
            .verify(
                &verifying,
                "synthetic-host",
                &signed.browserKey,
                &signed.hostKey,
            )
            .unwrap();
        let mut tampered = signed.clone();
        let replacement = if tampered.signature.starts_with('0') {
            "1"
        } else {
            "0"
        };
        tampered.signature.replace_range(..1, replacement);
        assert!(tampered
            .verify(
                &verifying,
                "synthetic-host",
                &signed.browserKey,
                &signed.hostKey
            )
            .is_err());
    }

    #[test]
    fn deframing_handles_every_split() {
        let payload = b"\x00{\"ok\":true}".to_vec();
        let mut wire = ((payload.len() as u32).to_be_bytes()).to_vec();
        wire.extend(&payload);
        for split in 1..wire.len() {
            let mut decoder = FrameDecoder::default();
            assert!(decoder.push(&wire[..split]).unwrap().is_empty());
            assert_eq!(decoder.push(&wire[split..]).unwrap(), vec![payload.clone()]);
            assert!(!decoder.partial());
        }
    }
}
