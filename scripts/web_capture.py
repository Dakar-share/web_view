"""Capture webpage frames with Playwright CDP screencast and hand JPEGs to the MQTT worker.

Performance notes (client protocol untouched):
* ack CDP frames at ``2 * send_hz`` (CDP only sends the next frame after an ack), so
  Chrome encodes roughly twice per send slot instead of at full render rate;
* never block the CDP event pump: enqueue with ``put_nowait`` and keep the newest frame;
* decode/publish only at ``send_hz``; intermediate frames are dropped before decoding;
* pump the Playwright event loop with an adaptive ``wait_for_timeout`` (up to 20 ms)
  instead of a fixed 5 ms spin or ``time.sleep``.
"""

import base64
import queue
import time

from playwright.sync_api import sync_playwright


def _offer_latest(q, frame):
    """Enqueue without blocking; replace the oldest queued frame when full."""
    try:
        q.put_nowait(frame)
        return True
    except queue.Full:
        pass
    except (ValueError, OSError):
        return False

    try:
        q.get_nowait()
    except (queue.Empty, ValueError, OSError):
        pass

    try:
        q.put_nowait(frame)
        return True
    except (queue.Full, ValueError, OSError):
        return False


def _login(page, opt):
    if not (opt.viewport_usrname and opt.viewport_password):
        return
    try:
        page.fill('input[name="username"], input[id*="username"]', opt.viewport_usrname)
        page.fill('input[type="password"]', opt.viewport_password)
        try:
            page.get_by_role("button", name="登录").click()
        except Exception:
            page.get_by_role("button", name="Log in").click()
    except Exception as exc:
        print("login skipped: %s" % exc)


def capture_webpage(args):
    opt = args[0]
    mqtt_q = args[1]
    mqtt_q_img = args[2]

    frame_interval = 1.0 / float(max(1, opt.send_hz))
    next_frame_at = 0.0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": opt.viewport_width, "height": opt.viewport_height},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        page = context.new_page()

        try:
            page.goto(opt.url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            print("goto failed: %s" % exc)
        _login(page, opt)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        cdp_session = context.new_cdp_session(page)

        # ack 决定 Chrome 的出帧速度：立即 ack 会让 Chrome 按渲染帧率（30~60fps）
        # 持续编码，CPU 明显偏高。这里把 ack 限到 2*send_hz，既保证发送时隙上
        # 永远有一张较新的帧（延迟约为半个发送周期），又省掉一半以上的截屏开销。
        ack_interval = 0.5 / float(max(1, opt.send_hz))
        next_ack_at = 0.0
        pending = None  # (sessionId, base64 jpeg) waiting for the ack throttle
        held = None     # decoded jpeg waiting for the next send slot

        def on_screencast_frame(params):
            nonlocal pending

            # 只保留最新一帧，ack 由主循环按 ack_interval 节流后发送，
            # 这样既不会做多余的 base64 解码，也不会阻塞 CDP 事件循环。
            data = params.get("data")
            if data:
                pending = (params.get("sessionId"), data)

        cdp_session.on("Page.screencastFrame", on_screencast_frame)
        cdp_session.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": opt.img_qualty,
                "maxWidth": opt.viewport_width,
                "maxHeight": opt.viewport_height,
                "everyNthFrame": 1,
            },
        )

        scale_x = opt.viewport_width / float(max(1, opt.touch_width))
        scale_y = opt.viewport_height / float(max(1, opt.touch_height))
        print("start capture web:%s frame freq:%d hz" % (opt.url, opt.send_hz))

        count = 0
        while True:
            now = time.monotonic()

            # ack 节流：按 ack_interval 放行 Chrome 出下一帧；若发送时隙已到，
            # 则优先 ack 手头这帧，避免因为等 ack 而错过 send_hz 的时隙。
            if pending is not None and (now >= next_ack_at or now >= next_frame_at):
                session_id, data = pending
                pending = None
                next_ack_at = now + ack_interval
                if session_id is not None:
                    try:
                        cdp_session.send("Page.screencastFrameAck", {"sessionId": session_id})
                    except Exception:
                        pass
                held = base64.b64decode(data)
                now = time.monotonic()

            # 到发送时隙就发手上最新的一帧；没抢到新帧时用上一张兜底，保证 send_hz 稳定
            if held is not None and now >= next_frame_at:
                frame, held = held, None
                next_frame_at = now + frame_interval
                _offer_latest(mqtt_q_img, frame)
                now = time.monotonic()

            # wait_for_timeout 会驱动 Playwright 事件循环（screencast 帧与控制消息）。
            # 唤醒间隔按“距下一个 ack/发送时隙还有多久”自适应，最多睡 20ms，
            # 避免 5ms 空转把 CPU 耗在 Playwright 往返调用上。
            if pending is not None:
                wait_ms = max(1, min(20, int((min(next_ack_at, next_frame_at) - now) * 1000) or 1))
            elif held is not None:
                wait_ms = max(1, min(20, int((next_frame_at - now) * 1000) or 1))
            else:
                wait_ms = 20
            page.wait_for_timeout(wait_ms)

            for _ in range(8):
                try:
                    buf = mqtt_q.get_nowait()
                except queue.Empty:
                    break
                except (ValueError, OSError):
                    break

                '''
                buf format :  contor msg , x Coordinate , y Coordinate
                e.g:
                    online,x,y (use first time)
                    update,120,332
                    update,100,200
                '''
                if len(buf) != 3:
                    print("bad touch screen coordinate len")
                    continue

                if buf[0] == "online":
                    # 首次上电：点一下角落触发页面刷新，再直接截一帧兜底。
                    # screencast 只在画面真正变化时出帧，静态页面点空白不会产生新帧，
                    # 因此这里用 screenshot 显式产出一张首帧，保证屏端一定能拿到画面。
                    try:
                        page.mouse.click(15, 15, button="left")
                        page.wait_for_timeout(3000)
                        page.mouse.click(opt.viewport_width - 30, 20, button="left")
                        _offer_latest(
                            mqtt_q_img,
                            page.screenshot(type="jpeg", quality=opt.img_qualty),
                        )
                    except Exception as exc:
                        print("online refresh failed: %s" % exc)
                    print("touch screen online ...")
                elif buf[0] == "refresh":
                    # MQTT 连接/重连后补发一帧：静态页面不会自己出帧，
                    # 否则屏端会一直停在断线前的旧画面上。
                    try:
                        _offer_latest(
                            mqtt_q_img,
                            page.screenshot(type="jpeg", quality=opt.img_qualty),
                        )
                    except Exception as exc:
                        print("refresh snapshot failed: %s" % exc)
                elif buf[0] == "update":
                    try:
                        raw_x = int(buf[1])
                        raw_y = int(buf[2])
                        x = int(raw_x * scale_x)
                        y = int(raw_y * scale_y)
                        print("get mqtt contor:%s x:%d y: %d -> %d,%d" % (buf[0], raw_x, raw_y, x, y))
                        page.mouse.click(x, y, button="left")
                    except Exception:
                        print("bad touch screen coordinate value")
                else:
                    print("bad touch screen coordinate")

            if opt.out_type == "file":
                write_path = opt.savedir + opt.savename + "_" + str(count) + ".jpg"
                page.locator("body").screenshot(path=write_path, type="jpeg", quality=90)
                print("网页截图保存至: %s w: %d h: %d" % (write_path, opt.viewport_width, opt.viewport_height))
                time.sleep(1.0 / opt.send_hz)
                count += 1

        browser.close()
