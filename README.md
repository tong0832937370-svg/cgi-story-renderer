# cgi-story-renderer

Minimal standalone HTML-to-JPEG Story card renderer (`1080×1920`) using Playwright Chromium and the open-source **Estedad** font family.

- Triggered on demand via `workflow_dispatch` with a JSON payload (`payload_json`).
- Contains only the HTML template, fonts, rendering script, and GitHub Actions workflow — no prompts, private assets, or credentials.
- Requires repository secrets `TG_BOT_TOKEN` and `TG_MEDIA_CHANNEL_ID` for delivery.
