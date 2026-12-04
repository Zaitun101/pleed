"""Drive the Telemost guest form in a private, muted Chrome with the bundled extension."""

from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pleed

from .recorder import RecorderError, room_of
from .recorder_chrome import Chrome, ChromeError, prepare_profile

if TYPE_CHECKING:
    from .recorder import Attempt, Recorders

log = logging.getLogger(__name__)

_JOIN = r"""
async (name, submit) => {
    const visible = (el) => !!el?.getClientRects().length;
    const all = (selector) => [...document.querySelectorAll(selector)].filter(visible);
    const button = (id) => all(`[data-testid="${id}"]`)[0];
    const denied = async (device) => (await navigator.permissions.query({name: device})).state === "denied";
    if (!await denied("microphone") || !await denied("camera")) return "device_restriction";
    if (button("end-call-alt-button")) {
        const off = (device) => button(`turn-on-${device}-button`) && !button(`turn-off-${device}-button`);
        if (!off("mic") || !off("camera")) return "device_restriction";
        const names = all('span[title][class*="TextName_"]').map(el => el.title);
        return names.includes(name) ? "admitted" : "identity_pending";
    }
    if (submit) {
        const input = all('[class*="displayNameInput_"] input, [class*="nameInput_"] input');
        const enter = button("enter-conference-button");
        if (input.length !== 1 || !enter) {
            if (enter) return "identity_unverified";
            return "loading";
        }
        for (const el of all("button")) {
            if (/^(Понятно|Got it|OK)$/i.test(el.textContent.trim()) && !el.disabled) el.click();
        }
        for (const device of ["mic", "camera"]) {
            const on = button(`turn-off-${device}-button`);
            if (on && !on.disabled) on.click();
            if (on || !button(`turn-on-${device}-button`)) return "loading";
        }
        const field = input[0];
        if (field.value !== name) {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, name);
            field.dispatchEvent(new Event("input", {bubbles: true}));
            return "loading";
        }
        if (enter.disabled || !field.isConnected || !enter.isConnected ||
            !visible(field) || !visible(enter)) {
            return "loading";
        }
        enter.click();
        return "submitted";
    }
    const text = document.body?.innerText ?? "";
    const refused = /не допустил|отказал в доступе|вам отказано|denied entry|was not admitted/i;
    if (refused.test(text)) {
        return "admission_denied";
    }
    return "waiting";
}
"""

_CONTINUE = """(() => {
    const button = document.querySelector('[data-testid="meeting-continue-in-browser-continue"]');
    if (button?.getClientRects().length && !button.disabled) button.click();
})()"""


class Guest:
    def __init__(self, chrome: Chrome, attempt: Attempt, bundle: Path, port: int) -> None:
        self.chrome = chrome
        self.room = attempt.room
        self.name = attempt.name
        self.url = f"https://{self.room[0]}/j/{self.room[1]}"
        self.frames: dict[str, str] = {}
        self.session = ""
        self.tab = None

        args = chrome.call("Browser.getBrowserCommandLine")["arguments"]
        if not {"--headless", "--mute-audio", "--disable-audio-output", "--disable-sync"} <= set(args):
            raise RecorderError("device_restriction")
        for device in ("microphone", "camera"):
            chrome.call("Browser.setPermission", permission={"name": device}, setting="denied")
        loaded = chrome.call("Extensions.loadUnpacked", path=str(bundle.resolve()))
        if loaded["id"] != pleed.CHROME_EXTENSION_ID:
            raise RecorderError("chrome_unavailable")
        bootstrap_url = f"chrome-extension://{loaded['id']}/recorder.html"
        _, self.bootstrap = chrome.new_tab(bootstrap_url)
        base = f"http://127.0.0.1:{port}"
        build = (bundle / "BUILD").read_text(encoding="utf-8").strip()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if chrome.evaluate(self.bootstrap, "location.href") == bootstrap_url:
                break
            time.sleep(0.1)
        else:
            raise RecorderError("chrome_unavailable")
        identity = chrome.evaluate(
            self.bootstrap,
            f"""(async () => {{
            const build = (await (await fetch(chrome.runtime.getURL("BUILD"))).text()).trim();
            const baseUrl = {json.dumps(base)};
            const token = {json.dumps(attempt.token)};
            const response = await fetch(baseUrl + "/v1/extension-config?recording_chooser=1", {{
                headers: {{Authorization: "Bearer " + token}}
            }});
            const config = await response.json();
            if (config.recorder?.attempt !== {json.dumps(attempt.id)}) return null;
            await chrome.storage.local.set({{token, baseUrl}});
            await chrome.runtime.sendMessage({{kind: "auth_changed"}});
            return [build, chrome.runtime.getManifest().version];
        }})()""",
        )
        if identity != [build, pleed.__version__]:
            raise RecorderError("chrome_unavailable")

    def open(self) -> None:
        existing = self.extension("return (await chrome.tabs.query({})).map(tab => tab.id);")
        _, self.session = self.chrome.new_tab("about:blank")
        self.tab = self.extension(f"""
            const existing = new Set({json.dumps(existing)});
            const tabs = (await chrome.tabs.query({{}})).filter(tab => !existing.has(tab.id));
            if (tabs.length !== 1) return null;
            const updated = await chrome.tabs.update(tabs[0].id, {{muted: true}});
            return updated.mutedInfo?.muted ? updated.id : null;
        """)
        if self.tab is None:
            raise RecorderError("device_restriction")
        target_url = self.chrome.call("Page.navigate", session=self.session, url=self.url)
        if target_url.get("errorText"):
            raise RecorderError("room_unavailable")

    def extension(self, body: str) -> Any:
        return self.chrome.evaluate(self.bootstrap, f"(async () => {{{body}}})()")

    def command(self, name: str) -> dict[str, Any]:
        return self.extension(f"""
            const command = {{kind: {json.dumps(name)}}};
            const answer = await chrome.tabs.sendMessage({self.tab}, command).catch(() => null);
            return answer || {{}};
        """)

    def in_room(self, url: str) -> bool:
        clean = url.split("?", 1)[0].split("#", 1)[0]
        room = room_of(clean)
        return room is not None and room[1] == self.room[1]

    def frame(self) -> tuple[str, str] | None:
        tree = self.chrome.call("Page.getFrameTree", session=self.session)["frameTree"]

        def find(node: dict[str, Any]) -> str | None:
            frame = node["frame"]
            if "/private-join/" in frame["url"] and self.in_room(frame["url"]):
                return frame["id"]
            for child in node.get("childFrames", []):
                if match := find(child):
                    return match
            return None

        if frame_id := find(tree):
            return self.session, frame_id
        for target in self.chrome.call("Target.getTargets")["targetInfos"]:
            url = target["url"]
            if target["type"] == "iframe" and "/private-join/" in url and self.in_room(url):
                target_id = target["targetId"]
                if target_id not in self.frames:
                    self.frames[target_id] = self.chrome.attach(target_id)
                session = self.frames[target_id]
                tree = self.chrome.call("Page.getFrameTree", session=session)
                return session, tree["frameTree"]["frame"]["id"]
        return None

    def inspect(self, *, submitted: bool) -> str:
        url = self.chrome.evaluate(self.session, "location.href")
        if url == "about:blank":
            return "loading"
        if not self.in_room(url):
            return "identity_unverified"
        if not self.extension(f"return (await chrome.tabs.get({self.tab})).mutedInfo?.muted === true;"):
            return "device_restriction"
        if not submitted:
            self.chrome.evaluate(self.session, _CONTINUE)
        frame = self.frame()
        if frame is None:
            return "loading"
        session, frame_id = frame
        world = self.chrome.call(
            "Page.createIsolatedWorld",
            session=session,
            frameId=frame_id,
            worldName="pleed-recorder",
        )
        return self.chrome.evaluate(
            session,
            f"({_JOIN})({json.dumps(self.name)}, {json.dumps(not submitted)})",
            context=world["executionContextId"],
        )

    def drain(self) -> bool:
        self.command("record_stop")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = self.command("guest_status")
            outbox = self.extension('return chrome.runtime.sendMessage({kind: "get_status"});')
            if status.get("drained") and not outbox.get("pendingItems"):
                return not any(
                    outbox.get(key) for key in ("lostAudio", "droppedItems", "unknownSessionItems")
                )
            time.sleep(0.25)
        return False


def run_guest(manager: Recorders, attempt: Attempt, executable: Path, port: int) -> None:
    profile = manager.root / "guest"
    chrome = guest = None
    error = None
    submitted = False
    try:
        if profile.exists():
            shutil.rmtree(profile)
        if attempt.stop.is_set():
            return
        prepare_profile(profile)
        chrome = Chrome(executable, profile)
        guest = Guest(chrome, attempt, manager.bundle, port)
        if attempt.stop.is_set():
            return
        guest.open()
        deadline = time.monotonic() + 90
        missed = 0
        while not attempt.stop.is_set():
            try:
                state = guest.inspect(submitted=submitted)
            except ChromeError:
                if chrome.process.poll() is not None or missed > 3:
                    raise
                missed += 1
                attempt.stop.wait(0.25)
                continue
            missed = 0
            if state in ("device_restriction", "identity_unverified", "admission_denied"):
                raise RecorderError(state)
            if state == "submitted":
                submitted = True
                with manager.lock:
                    if not attempt.stop.is_set():
                        attempt.phase = "waiting"
            if state == "admitted" and not attempt.admitted:
                with manager.lock:
                    manager.check(attempt.room)
                    if not attempt.stop.is_set():
                        attempt.admitted = True
            if attempt.admitted:
                if state != "admitted":
                    raise RecorderError("left_room")
                if attempt.session is None:
                    reply = guest.command("guest_start")
                    if reply.get("failure"):
                        raise RecorderError("identity_unverified")
                elif guest.command("guest_status").get("failure"):
                    raise RecorderError("device_restriction")
            if attempt.phase != "recording" and time.monotonic() > deadline:
                code = "admission_timeout" if submitted and not attempt.admitted else "room_unavailable"
                raise RecorderError(code)
            attempt.stop.wait(0.25)
    except RecorderError as exc:
        log.info("Telemost recorder stopped (%s)", exc.code)
        error = exc.code
    except (ChromeError, OSError, KeyError) as exc:
        log.warning("managed Chrome failed (%s)", type(exc).__name__)
        error = "chrome_unavailable" if not submitted else "left_room"
    finally:
        if guest and attempt.admitted:
            with manager.lock:
                attempt.phase = "saving"
            try:
                drained = guest.drain()
            except (ChromeError, OSError):
                drained = False
            if not drained or attempt.session and not attempt.ended:
                error = error or "incomplete"
                if attempt.session:
                    try:
                        manager.store.mark_incomplete(attempt.session)
                    except OSError:
                        log.warning("could not update the incomplete recording flag")
        try:
            if chrome:
                chrome.close()
            shutil.rmtree(profile)
        except FileNotFoundError:
            pass
        except OSError:
            error = error or "incomplete"
            log.warning("guest profile cleanup did not finish")
        with manager.lock:
            attempt.error = error
            attempt.phase = "failed" if error else "stopped"
            (manager.root / "active.json").unlink(missing_ok=True)
