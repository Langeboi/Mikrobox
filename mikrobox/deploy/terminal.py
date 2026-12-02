"""Live console in the browser: relay a device's SSH, serial or MAC-Telnet session over a websocket."""

from __future__ import annotations

import asyncio
import json
import threading

from fastapi import WebSocket, WebSocketDisconnect

from .config import DeploySettings
from .models import Device
from .transports import open_stream


async def device_console(ws: WebSocket, device: Device, settings: DeploySettings) -> None:
    await ws.accept()
    loop = asyncio.get_running_loop()
    try:
        stream, _ = await loop.run_in_executor(
            None, lambda: open_stream(device.target, device.credentials, settings, "", "xterm-256color")
        )
    except Exception as e:  # noqa: BLE001 - shown to the user in the terminal
        await ws.send_text(f"\r\n\x1b[31mCould not connect to {device.name}: {e}\x1b[0m\r\n")
        await ws.close(code=1011, reason="connect failed")
        return

    out: asyncio.Queue[bytes | None] = asyncio.Queue()
    stop = threading.Event()

    def reader() -> None:
        try:
            while not stop.is_set():
                data = stream.read(0.3)
                if data:
                    loop.call_soon_threadsafe(out.put_nowait, data)
        except Exception:  # noqa: BLE001 - EOF or a dropped link ends the session
            pass
        loop.call_soon_threadsafe(out.put_nowait, None)

    threading.Thread(target=reader, daemon=True, name=f"console-{device.name}").start()

    async def outbound() -> None:
        while (data := await out.get()) is not None:
            await ws.send_bytes(data)

    async def inbound() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("text"):
                try:
                    ctl = json.loads(msg["text"])
                except ValueError:
                    ctl = None
                if isinstance(ctl, dict) and "resize" in ctl and hasattr(stream, "resize"):
                    cols, rows = ctl["resize"]
                    await loop.run_in_executor(None, stream.resize, int(cols), int(rows))
                    continue
                data = msg["text"].encode()
            else:
                data = msg.get("bytes") or b""
            if data:
                await loop.run_in_executor(None, stream.write, data)

    if device.target.transport.value == "serial":
        await loop.run_in_executor(None, stream.write, b"\r")  # wake the console up
    tasks = [asyncio.create_task(outbound()), asyncio.create_task(inbound())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        stop.set()
        await loop.run_in_executor(None, stream.close)
        try:
            await ws.close()
        except RuntimeError:
            pass
