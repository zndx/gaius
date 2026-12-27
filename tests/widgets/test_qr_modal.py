"""The bookmarks QR sits in the middle of its dialog."""

import pytest
from textual.app import App

from gaius.app import QRCodeModal
from gaius.auth.x_oauth import oauth_go_url


class QRHost(App):
    def on_mount(self) -> None:
        self.push_screen(QRCodeModal("X OAuth Authorization URL", oauth_go_url("state-1")))


@pytest.mark.asyncio
async def test_qr_block_is_centered_in_the_dialog() -> None:
    app = QRHost()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        dialog = app.screen.query_one("Vertical")
        qr = app.screen.query_one("#qr-display")
        dialog_mid = dialog.region.x + dialog.region.width / 2
        qr_mid = qr.region.x + qr.region.width / 2
        assert abs(qr_mid - dialog_mid) <= 1
        # Centering the block must not wrap the code.
        lines = [line for line in str(qr.render()).splitlines() if line.strip()]
        assert lines
        assert max(len(line) for line in lines) == min(len(line) for line in lines)
