"""One-shot WebSocket liveness diagnostic for a CloakBrowser page.

Run from inside the n8n-scripts container:
    python3 tooling/ws_diagnostic.py [profile]

Connects via CDP, checks navigator.onLine, WS performance entries,
listens for live WebSocket frames, and reports. No page reloads.
"""

import asyncio
import json
import sys
import urllib.request


async def diagnose(profile: str = "airbnb_com"):
    from playwright.async_api import async_playwright

    cdp_url = f"http://cloakbrowser-{profile.replace('_', '-').replace('-com', '')}:9222"
    # Try service name from registry if available
    try:
        registry_path = "local/config/browsers.json"
        with open(registry_path) as f:
            reg = json.load(f)
        entry = reg["profiles"][profile]
        cdp_url = f"http://{entry['service']}:9222"
    except Exception:
        pass

    print(f"CDP URL: {cdp_url}")

    # Discover WS URL
    req = urllib.request.Request(f"{cdp_url}/json/version")
    req.add_header("Host", f"localhost:9222")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
    except Exception as e:
        print(f"FAILED to reach CDP: {e}")
        return
    ws_url = data["webSocketDebuggerUrl"]
    # Rewrite hostname
    from urllib.parse import urlparse
    ws_parsed = urlparse(ws_url)
    cdp_parsed = urlparse(cdp_url)
    ws_url = ws_url.replace(
        f"{ws_parsed.hostname}:{ws_parsed.port or 9222}",
        f"{cdp_parsed.hostname}:{cdp_parsed.port or 9222}",
    )
    print(f"WS URL: {ws_url}")

    pw = await async_playwright().start()
    print("Connecting over CDP (10s timeout)...")
    try:
        browser = await asyncio.wait_for(
            pw.chromium.connect_over_cdp(ws_url), timeout=10
        )
    except asyncio.TimeoutError:
        print("CONNECT TIMED OUT — page target is likely frozen (CDP hangs on session attach)")
        await pw.stop()
        return
    except Exception as e:
        print(f"CONNECT FAILED: {e}")
        await pw.stop()
        return

    ctx = browser.contexts[0]
    page = ctx.pages[0] if ctx.pages else None
    if not page:
        print("No pages open — nothing to diagnose")
        await browser.close()
        await pw.stop()
        return

    print(f"Page URL: {page.url}")

    # 1. Quick JS eval — if this hangs, page is frozen
    try:
        online = await asyncio.wait_for(
            page.evaluate("() => navigator.onLine"), timeout=5
        )
        print(f"navigator.onLine: {online}")
    except asyncio.TimeoutError:
        print("JS evaluate TIMED OUT — page is frozen/unresponsive")
        await browser.close()
        await pw.stop()
        return

    title = await page.title()
    print(f"Title: {title}")

    # 2. WebSocket performance entries
    ws_info = await page.evaluate("""() => {
        const entries = performance.getEntriesByType("resource")
            .filter(e => e.name.startsWith("wss://") || e.name.startsWith("ws://"));
        return entries.map(e => ({
            name: e.name.substring(0, 150),
            startTime: Math.round(e.startTime),
            duration: Math.round(e.duration),
        }));
    }""")
    print(f"\nWS performance entries: {len(ws_info)}")
    for w in ws_info[-5:]:
        print(f"  {w}")

    # 3. Network activity summary
    net = await page.evaluate("""() => {
        const now = performance.now();
        const all = performance.getEntriesByType("resource");
        const recent = all.filter(e => (now - e.startTime) < 60000);
        const last = all.length ? all[all.length-1] : null;
        return {
            total: all.length,
            last_60s: recent.length,
            perf_now_s: Math.round(now / 1000),
            last_entry: last ? {
                name: last.name.substring(0, 100),
                age_s: Math.round((now - last.startTime) / 1000)
            } : null
        };
    }""")
    print(f"\nNetwork activity:")
    print(f"  Total entries: {net['total']}")
    print(f"  Last 60s: {net['last_60s']}")
    print(f"  Page uptime: {net['perf_now_s']}s ({round(net['perf_now_s']/3600, 1)}h)")
    if net.get("last_entry"):
        print(f"  Last request: {net['last_entry']['name']} ({net['last_entry']['age_s']}s ago)")

    # 4. Service worker status
    sw_info = await page.evaluate("""async () => {
        if (!navigator.serviceWorker) return "no serviceWorker API";
        const reg = await navigator.serviceWorker.getRegistration();
        if (!reg) return "no registration";
        const sw = reg.active || reg.waiting || reg.installing;
        return sw ? {state: sw.state, scriptURL: sw.scriptURL.substring(0, 80)} : "no worker";
    }""")
    print(f"\nService Worker: {sw_info}")

    # 5. Listen for WebSocket frames via CDP Network domain
    cdp_session = await ctx.new_cdp_session(page)
    frames = []

    def on_any(event_type):
        def handler(params):
            payload = ""
            if "response" in params:
                payload = params["response"].get("payloadData", "")[:60]
            elif "url" in params:
                payload = params["url"][:100]
            elif "errorMessage" in params:
                payload = params["errorMessage"][:80]
            frames.append((event_type, payload))
        return handler

    cdp_session.on("Network.webSocketFrameReceived", on_any("recv"))
    cdp_session.on("Network.webSocketFrameSent", on_any("sent"))
    cdp_session.on("Network.webSocketCreated", on_any("created"))
    cdp_session.on("Network.webSocketClosed", on_any("closed"))
    cdp_session.on("Network.webSocketFrameError", on_any("error"))
    await cdp_session.send("Network.enable")

    listen_s = 25
    print(f"\nListening for WebSocket frames ({listen_s}s)...")
    await asyncio.sleep(listen_s)

    print(f"Frames observed: {len(frames)}")
    for event_type, payload in frames[:20]:
        print(f"  {event_type:8s} | {payload}")
    if not frames:
        print("  ** NO WebSocket activity — connection is dead **")

    # 6. DOM body snippet
    snippet = await page.evaluate(
        "() => (document.body?.innerText || '').substring(0, 500)"
    )
    print(f"\nBody text (first 300 chars):\n{snippet[:300]}")

    await cdp_session.detach()
    await browser.close()
    await pw.stop()
    print("\nDone.")


if __name__ == "__main__":
    profile = sys.argv[1] if len(sys.argv) > 1 else "airbnb_com"
    asyncio.run(diagnose(profile))
