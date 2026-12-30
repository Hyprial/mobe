use std::sync::Arc;
use std::time::Duration;

use bytes::BytesMut;
use tokio::time::timeout;
use webrtc::data_channel::DataChannel;

use crate::protocol::{MAX_DC_MESSAGE, MAX_FRAME};

pub const HIGH_WATER: usize = 256 * 1024;
pub const LOW_WATER: u32 = 64 * 1024;

pub async fn send_frame(
    channel: &Arc<dyn DataChannel>,
    payload: &[u8],
    authorized: impl Fn() -> bool,
) -> Result<(), &'static str> {
    if payload.is_empty() || payload.len() > MAX_FRAME {
        return Err("invalid_frame");
    }
    let header = (payload.len() as u32).to_be_bytes();
    if payload.len() + header.len() <= MAX_DC_MESSAGE {
        let mut joined = Vec::with_capacity(header.len() + payload.len());
        joined.extend(header);
        joined.extend(payload);
        return send_chunk(channel, &joined, &authorized).await;
    }
    send_chunk(channel, &header, &authorized).await?;
    for chunk in payload.chunks(MAX_DC_MESSAGE) {
        send_chunk(channel, chunk, &authorized).await?;
    }
    Ok(())
}

async fn send_chunk(
    channel: &Arc<dyn DataChannel>,
    chunk: &[u8],
    authorized: &impl Fn() -> bool,
) -> Result<(), &'static str> {
    if !authorized() {
        return Err("unauthorized");
    }
    timeout(Duration::from_secs(15), channel.send(BytesMut::from(chunk)))
        .await
        .map_err(|_| "send_timeout")?
        .map_err(|_| "channel_closed")
}
