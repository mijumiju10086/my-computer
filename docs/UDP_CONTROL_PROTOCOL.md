# UDP Control Channel Protocol (Port 19814)

## Overview

When Wi-Fi mode is active, PivotLink establishes a persistent TCP control stream on port `19813` and upgrades high-frequency pointer/scroll events (`M`, `S`, `H`, `Z`) to a fire-and-forget UDP fast-path on port `19814`.

## Handshake & MAC Negotiation (TCP 19813)

The desktop client sends an `AUTH` line upon connecting:

```text
AUTH <token> UDP=<desktop_lan_ip>:19814 NONCE=<16_hex_nonce> MAC=hmac256
```

- `MAC=hmac256`: advertises support for keyed `HMAC-SHA256` (truncated to 128-bit / 32 hex chars).
- Older desktop clients that omit `MAC=` remain compatible with newer HarmonyOS servers, which select `sha256_legacy`.
- Older HarmonyOS servers that ignore unknown `AUTH` fields continue sending `sha256_legacy` packets; the desktop receiver accepts both modes on probe when `_udp_mac_mode == "auto"`.

## Packet Format (UDP 19814)

```text
<seq> <mac> <cmd>
```

| Mode | Tag Length | Computation |
| --- | --- | --- |
| `hmac256` (preferred) | 32 lowercase hex chars (128-bit) | `HMAC-SHA256(key=token, msg="<nonce>:<seq>:<cmd>")[:32]` |
| `sha256_legacy` (fallback) | 16 lowercase hex chars (64-bit) | `SHA-256("<token>:<nonce>:<seq>:<cmd>")[:16]` |

Supported commands:
- `P <nonce>` (`seq == 0`): probe packet. On valid MAC + matching nonce, the desktop locks `_udp_mac_mode` to the matched mode (`hmac256` or `sha256_legacy`) and responds `UDP_OK <nonce>\n` over TCP 19813.
- `M <dx> <dy>`: relative pointer move.
- `S <delta>`: vertical scroll.
- `H <delta>`: horizontal scroll.
- `Z <delta>`: zoom.

## Security Properties

1. **No mid-session downgrade**: Once a session validates a `hmac256` packet or probe, `_udp_mac_mode` locks to `"hmac256"` and rejects legacy 16-hex tags for the rest of the session.
2. **Replay protection**: Non-probe packets require strictly increasing `seq > _udp_last_seq` bound to the per-connection `nonce`.
3. **Constant-time comparison**: Both modes verify tags using `hmac.compare_digest`.
4. **Source IP binding**: Packets are only accepted from the authenticated peer IP (`_udp_allowed_ip`).
