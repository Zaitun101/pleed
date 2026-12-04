"""Private DevTools pipe to the recorder's own headless Chrome process."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any


class ChromeError(Exception):
    """Chrome is unavailable or refused a recorder operation."""


class Chrome:
    def __init__(self, executable: Path, profile: Path) -> None:
        import msvcrt

        from ._proc import no_window, track

        child_read, parent_write = os.pipe()
        parent_read, child_write = os.pipe()
        self._write = os.fdopen(parent_write, "wb", buffering=0)
        self._read = os.fdopen(parent_read, "rb")
        try:
            handles = [msvcrt.get_osfhandle(fd) for fd in (child_read, child_write)]
            startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            self.process = subprocess.Popen(
                [
                    str(executable),
                    f"--user-data-dir={profile}",
                    "--headless",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-sync",
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--mute-audio",
                    "--disable-audio-output",
                    "--enable-automation",
                    "--autoplay-policy=no-user-gesture-required",
                    "--remote-debugging-pipe",
                    f"--remote-debugging-io-pipes={handles[0]},{handles[1]}",
                    "--enable-unsafe-extension-debugging",
                    "about:blank",
                ],
                startupinfo=startup,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **no_window(),
            )
            track(self.process)
        except BaseException:
            self._read.close()
            self._write.close()
            raise
        finally:
            os.close(child_read)
            os.close(child_write)

        self._replies: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._seq = 0
        self._reader = threading.Thread(target=self._receive, daemon=True)
        self._reader.start()

    def _receive(self) -> None:
        pending = b""
        try:
            while block := self._read.read1(65536):
                *frames, pending = (pending + block).split(b"\0")
                for frame in frames:
                    reply = json.loads(frame)
                    if "id" in reply:
                        self._replies.put(reply)
        except (OSError, ValueError):
            pass
        finally:
            self._replies.put(None)

    def call(self, method: str, *, session: str | None = None, **params: Any) -> dict[str, Any]:
        self._seq += 1
        message = {"id": self._seq, "method": method, "params": params}
        if session is not None:
            message["sessionId"] = session
        try:
            self._write.write(json.dumps(message).encode() + b"\0")
            while (reply := self._replies.get(timeout=8)) is not None:
                if reply["id"] == self._seq:
                    if "result" in reply:
                        return reply["result"]
                    break
        except (OSError, queue.Empty):
            pass
        raise ChromeError(method)

    def new_tab(self, url: str) -> tuple[str, str]:
        target = self.call("Target.createTarget", url=url, background=True)["targetId"]
        return target, self.attach(target)

    def attach(self, target: str) -> str:
        return self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]

    def evaluate(self, session: str, expression: str, *, context: int | None = None) -> Any:
        options = {"contextId": context} if context is not None else {}
        result = self.call(
            "Runtime.evaluate",
            session=session,
            expression=expression,
            awaitPromise=True,
            returnByValue=True,
            disableBreaks=True,
            **options,
        )
        if "exceptionDetails" in result:
            raise ChromeError("Runtime.evaluate")
        return result["result"].get("value")

    def close(self) -> None:
        from ._proc import kill_tree

        # Closing the control pipe also closes Chrome if the daemon itself dies.
        self._write.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            kill_tree(self.process)
            self.process.wait()
        self._reader.join(timeout=2)
        self._read.close()


def prepare_profile(profile: Path) -> None:
    default = profile / "Default"
    default.mkdir(parents=True)
    (default / "Preferences").write_text(
        json.dumps(
            {
                "profile": {
                    "default_content_setting_values": {"media_stream_mic": 2, "media_stream_camera": 2}
                },
                "signin": {"allowed": False},
                "credentials_enable_service": False,
            }
        ),
        encoding="utf-8",
    )
