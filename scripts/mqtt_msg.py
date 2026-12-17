"""MQTT worker: receive JPEG frames and publish them as protocol-compatible byte chunks.

The wire format is unchanged: every frame is split into ``send_buffer`` sized
chunks and published in order on ``mqtt_send_screen_topic`` with QoS 0, so the
existing ESP32 client keeps working. Only the internal pipeline is optimised:

* frames travel through the inter-process queue as a whole, not as N chunks;
* the newest frame always wins, stale frames are dropped instead of queued;
* publishes happen only while the broker link keeps up (pending-chunk backpressure),
  and a frame held back by the throttle is re-sent once the link recovers instead
  of being discarded (a static page never produces a replacement frame);
* bytes are published directly (no extra copy), and touch messages stay responsive.
"""

import logging
import queue
import socket
import time

import paho.mqtt.client as mqtt

logger = logging.getLogger("mqtt_msg")


class FramePublisher:
    def __init__(self, opt, q_recv, q_send):
        self.opt = opt
        self.q_recv = q_recv
        self.q_send = q_send

        try:
            self.chunk_size = int(opt.send_buffer)
        except (TypeError, ValueError):
            self.chunk_size = 0
        if self.chunk_size <= 0:
            self.chunk_size = 2000

        # 允许在途的最大分块数，超过说明链路跟不上，直接丢弃旧帧降低延迟。
        # 约 2 帧的量：QoS0 没有 ACK 反馈，队列越长画面越陈旧。
        self.max_pending = max(32, int(getattr(opt, "send_hz", 10) or 10) * 4)
        self.pending = 0
        self.connected = False
        self._last_behind_log = 0.0

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION1,
            client_id=opt.mqtt_client_id,
            clean_session=True,
            userdata=self,
        )
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.on_publish = self._on_publish

        if opt.mqtt_usrname and opt.mqtt_password:
            self.client.username_pw_set(opt.mqtt_usrname, opt.mqtt_password)

        self.client.reconnect_delay_set(min_delay=1, max_delay=5)

    # ------------------------------------------------------------------
    # MQTT callbacks
    # ------------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, rc):
        self.connected = rc == 0
        self.pending = 0
        if not self.connected:
            logger.warning("MQTT connect failed, rc=%s", rc)
            return
        # 断线重连后重新订阅，保证触摸控制不丢失
        client.subscribe(self.opt.mqtt_recv_ctrl_topic, qos=0)
        # 发送缓冲不能太大：QoS0 无重传，内核缓冲里的旧帧就是纯延迟。
        # 128KB 足以覆盖常见 WiFi RTT 的带宽时延积，同时把最坏陈旧度限制在 ~1 秒。
        try:
            client.socket().setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 128 * 1024)
        except (OSError, AttributeError):
            pass
        logger.info(
            "MQTT connected: %s:%s, %s -> %s, chunk=%d",
            self.opt.mqtt_broker,
            self.opt.mqtt_port,
            self.opt.mqtt_recv_ctrl_topic,
            self.opt.mqtt_send_screen_topic,
            self.chunk_size,
        )
        # 连接/重连成功后请求补发一帧：静态页面不会自己出帧，
        # 否则断线期间屏端会一直停在旧画面上。
        self._request_snapshot()

    def _on_disconnect(self, client, userdata, rc):
        self.connected = False
        self.pending = 0
        if rc != 0:
            logger.warning("MQTT disconnected, rc=%s", rc)

    def _on_publish(self, client, userdata, mid):
        if self.pending > 0:
            self.pending -= 1

    def _request_snapshot(self):
        """Ask the capture process for one explicit screenshot on (re)connect."""
        try:
            self.q_recv.put_nowait(["refresh", "0", "0"])
        except queue.Full:
            pass

    def _on_message(self, client, userdata, msg):
        try:
            payload = msg.payload.decode("utf-8").split(",")
        except UnicodeDecodeError:
            return
        # 控制队列只保留最新消息，避免点击积压
        try:
            self.q_recv.put_nowait(payload)
        except queue.Full:
            try:
                self.q_recv.get_nowait()
            except queue.Empty:
                pass
            try:
                self.q_recv.put_nowait(payload)
            except queue.Full:
                pass

    # ------------------------------------------------------------------
    # Frame publishing
    # ------------------------------------------------------------------
    def _publish_frame(self, frame):
        topic = self.opt.mqtt_send_screen_topic
        step = self.chunk_size
        for offset in range(0, len(frame), step):
            payload = frame[offset:offset + step]
            self.pending += 1
            info = self.client.publish(topic, payload, qos=0, retain=False)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                if self.pending > 0:
                    self.pending -= 1
                return False
        return True

    def _take_latest_frame(self, block=True):
        if block:
            frame = self.q_send.get()
        else:
            try:
                frame = self.q_send.get_nowait()
            except queue.Empty:
                return None
        # 排空积压，只发布最新一帧，旧帧直接丢弃
        while True:
            try:
                frame = self.q_send.get_nowait()
            except queue.Empty:
                break
        return frame

    def run(self):
        try:
            self.client.connect(self.opt.mqtt_broker, self.opt.mqtt_port, keepalive=60)
        except Exception as exc:  # 首次连接失败时交给 loop_start 后台重连
            logger.warning("initial MQTT connect failed, retrying in background: %s", exc)
        self.client.loop_start()

        # 链路拥塞时被扣下的最新帧：等 pending 回落后补发。
        # 采集端只在画面变化时出帧，直接丢弃会让静态页面永久停在上一帧。
        deferred = None

        try:
            while True:
                fresh = self._take_latest_frame(block=deferred is None)
                if fresh:
                    deferred = fresh  # 新帧总是覆盖待补发帧
                if deferred is None:
                    continue

                if not self.connected:
                    # 断线期间画面已陈旧，丢弃后由重连时的 snapshot 补帧
                    deferred = None
                    continue

                if self.pending > self.max_pending:
                    now = time.monotonic()
                    if now - self._last_behind_log >= 5.0:
                        self._last_behind_log = now
                        logger.warning(
                            "MQTT link is behind (%d chunks in flight), deferring latest frame",
                            self.pending,
                        )
                    time.sleep(0.01)  # 等 on_publish 回收在途额度
                    continue

                frame, deferred = deferred, None
                self._publish_frame(frame)
        finally:
            self.client.loop_stop()


def mqtt_worker(args):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    FramePublisher(args[0], args[1], args[2]).run()
