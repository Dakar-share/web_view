import argparse
import copy
import json
import multiprocessing
import os
import sys
import time

from mqtt_msg import mqtt_worker
from web_capture import capture_webpage

_ENV_LOADED = False
_RUNNING_AS_ADDON = False


def parse_opt(known=False):
    parser = argparse.ArgumentParser()
    # mqtt broker config
    parser.add_argument('--mqtt_broker', type=str, default="192.168.3.37", help='mqtt boker server ip')
    parser.add_argument('--mqtt_port', type=int, default=1883, help='mqtt boker port')
    parser.add_argument('--mqtt_client_id', type=str, default= f"python-mqtt-sub-{int(time.time())}", help='mqtt client id')
    parser.add_argument('--mqtt_usrname', type=str, default="usrname", help='mqtt boker usrname')
    parser.add_argument('--mqtt_password', type=str, default="***", help='mqtt boker password')
    parser.add_argument('--mqtt_recv_ctrl_topic', type=str, default="/homeassiatant/sensor_86/touch_x_y",help='recv torch coordinates form mqtt')
    #if out_type == mqtt
    parser.add_argument('--mqtt_send_screen_topic', type=str, default="/homeassiatant/sensor_86/webshot",help='send webpage screenshot to mqtt')
    parser.add_argument('--mqtt_recv_queue_len', type=int, default=2, help='mqtt queue recv len')
    parser.add_argument('--mqtt_send_queue_len', type=int, default=20, help='mqtt queue send len')

    # webview config
    parser.add_argument('--viewport_width', type=int, default=480, help='config web windows width')
    parser.add_argument('--viewport_height', type=int, default=480, help='config web windows height')
    parser.add_argument('--viewport_usrname', type=str, default="usrname", help='mqtt boker usrname')
    parser.add_argument('--viewport_password', type=str, default="***", help='mqtt boker password')
    parser.add_argument('--img_qualty', type=int, default=90, help='screenshort qualty')
    # normal config
    parser.add_argument('--touch_width', type=int, default=480, help='config web windows width')
    parser.add_argument('--touch_height', type=int, default=480, help='config web windows height')
    parser.add_argument('--url', type=str, default="http://192.168.3.37:8123/hacs-databoard/home", help='control & screenshot url addr')
    parser.add_argument('--send_hz', type=int, default=10, help='send frq (hz)')
    parser.add_argument('--out_type', type=str, default="mqtt", help='send screen(shot) to mqtt or file or multicas_udp')
    parser.add_argument('--send_buffer', type=int, default=2000,help='send image buffer')
    #if out-type == file
    parser.add_argument('--savedir', type=str, default="./",help='save screenshot dir')
    parser.add_argument('--savename', type=str, default="webpage_screenshot", help='save screenshot file name')
    #if out-type == multicas_udp
    parser.add_argument('--multicas_udp_ip', type=str, default="multicas udp",help='multicas udp ip')
    parser.add_argument('--multicas_udp_port', type=int, default=62328, help='multicas udp port')
    return parser.parse_known_args()[0] if known else parser.parse_args()


def _load_runtime_env():
    """Load .env / Home Assistant options.json once."""
    global _ENV_LOADED, _RUNNING_AS_ADDON
    if _ENV_LOADED:
        return
    _ENV_LOADED = True

    if 'PYTHON_IN_DOCKER' not in os.environ:
        import dotenv
        dotenv.load_dotenv(verbose=True)

    if os.path.isfile('/data/options.json'):
        with open('/data/options.json') as f:
            options = json.load(f)
        for key, value in options.items():
            if value is not None:
                os.environ[key] = str(value)
        _RUNNING_AS_ADDON = True
        print("当前以Homeassistant Add-on 形式运行.")


def _env_str(name, default=""):
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _env_int(name, default):
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError:
        return default


def init_opt_by_docker_env(opt, screen_num):
    _load_runtime_env()

    opt.mqtt_broker = _env_str("MQTT_BROKER", opt.mqtt_broker)
    opt.mqtt_port = _env_int("MQTT_PORT", opt.mqtt_port)
    opt.mqtt_usrname = _env_str("MQTT_USRNAME", "")
    opt.mqtt_password = _env_str("MQTT_PASSWD", "")
    opt.viewport_width = _env_int("WEB%d_VIEW_WIDTH" % screen_num, opt.viewport_width)
    opt.viewport_height = _env_int("WEB%d_VIEW_HEIGHT" % screen_num, opt.viewport_height)
    opt.url = _env_str("SCREEN%d_URL" % screen_num, opt.url)
    opt.touch_width = _env_int("SCREEN%d_WIDTH" % screen_num, opt.touch_width)
    opt.touch_height = _env_int("SCREEN%d_HEIGHT" % screen_num, opt.touch_height)
    opt.viewport_usrname = _env_str("SCREEN%d_USRNAME" % screen_num, "")
    opt.viewport_password = _env_str("SCREEN%d_PASSWD" % screen_num, "")
    opt.mqtt_send_screen_topic = _env_str("SCREEN%d_SEND_TOPIC" % screen_num, opt.mqtt_send_screen_topic)
    opt.mqtt_recv_ctrl_topic = _env_str("SCREEN%d_RCV_TOPIC" % screen_num, opt.mqtt_recv_ctrl_topic)
    opt.send_hz = _env_int("SCREEN%d_DUMP_HZ" % screen_num, opt.send_hz)
    opt.send_buffer = _env_int("SCREEN%d_SEND_BUFFER" % screen_num, opt.send_buffer)
    opt.img_qualty = _env_int("SCREEN%d_JPEG_QUALITY" % screen_num, opt.img_qualty)

    print("screen%d: %s %dx%d -> %dx%d @%dHz, jpeg q=%d, chunk=%d" % (
        screen_num, opt.url, opt.viewport_width, opt.viewport_height,
        opt.touch_width, opt.touch_height, opt.send_hz, opt.img_qualty, opt.send_buffer))


def get_enabled_screens():
    """Return the configured 1-based screen indexes (empty means CLI mode)."""
    _load_runtime_env()
    screens = []
    for i in range(1, 6):
        if _env_str("SCREEN%d_URL" % i, ""):
            screens.append(i)
    return screens


def main():
    opt = parse_opt()
    screens = get_enabled_screens()
    if screens:
        targets = screens
    elif _RUNNING_AS_ADDON:
        print("未配置 SCREEN1_URL ~ SCREEN5_URL，退出。")
        sys.exit(1)
    else:
        targets = [None]

    print("start %d screen capture.." % len(targets))
    jobs = []
    for screen_num in targets:
        screen_opt = copy.copy(opt)
        if screen_num is not None:
            init_opt_by_docker_env(screen_opt, screen_num)

        # 每个屏幕使用独立 client id，避免同名客户端互相踢下线
        screen_opt.mqtt_client_id = "%s-s%s-%d" % (
            opt.mqtt_client_id, screen_num if screen_num is not None else 0, os.getpid())

        # 控制队列只关心最新坐标；图像队列按帧缓存，少量即可，积压会被丢弃
        q_recv = multiprocessing.Queue(maxsize=max(1, screen_opt.mqtt_recv_queue_len))
        q_send = multiprocessing.Queue(maxsize=max(2, min(screen_opt.mqtt_send_queue_len, 4)))
        args = [screen_opt, q_recv, q_send]

        p = multiprocessing.Process(target=mqtt_worker, args=(args,), name="mqtt-%s" % screen_num)
        jobs.append(p)
        p.start()

        p = multiprocessing.Process(target=capture_webpage, args=(args,), name="capture-%s" % screen_num)
        jobs.append(p)
        p.start()

    try:
        for job in jobs:
            job.join()
        print("所有线程已退出，程序结束。")
    except KeyboardInterrupt:
        pass
    finally:
        for job in jobs:
            if job.is_alive():
                job.terminate()
        for job in jobs:
            job.join(timeout=2)
        sys.exit(0)


if __name__ == '__main__':
    main()
