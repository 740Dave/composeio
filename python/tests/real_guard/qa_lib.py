"""QA helpers: a throwaway loopback mosquitto and an independent MQTT 5 sniffer.

Independent of the build: raw paho only, no composeio code, so what the sniffer
records is what was on the wire, not what the transport believes it sent.
"""
from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import threading
import time

import paho.mqtt.client as paho

QA = os.path.dirname(os.path.abspath(__file__))
WORK = os.environ.get("GUARD_WORK") or QA


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Mosquitto:
    """127.0.0.1 only, persistence on, autosave far away (so SIGKILL loses state)."""

    def __init__(self, name: str):
        self.dir = os.path.join(WORK, f"mosq-{name}-{os.getpid()}")
        os.makedirs(self.dir, exist_ok=True)       # a fresh, empty folder per run
        self.port = free_port()
        self.conf = os.path.join(self.dir, "mosquitto.conf")
        with open(self.conf, "w") as f:
            f.write(f"listener {self.port} 127.0.0.1\nallow_anonymous true\n"
                    f"persistence true\npersistence_location {self.dir}/\n"
                    f"persistence_file mosq.db\nautosave_interval 3600\n"
                    f"autosave_on_changes false\n")
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen([shutil.which("mosquitto"), "-c", self.conf],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 10
        while time.time() < end:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("mosquitto did not come up")

    def kill9(self):
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(10)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(10)


def _client(cid):
    from composeio.paho_compat import new_paho_client
    return new_paho_client(mqtt=paho, client_id=cid, protocol=paho.MQTTv5)


def read_retained(port, topic, timeout=2.0):
    """A FRESH subscriber: dict(payload, expiry, retain) of the retained copy, or None."""
    got, done = {}, threading.Event()
    c = _client(f"qa-reader-{time.monotonic_ns()}")

    def on_connect(c, u, f, rc, p=None):
        c.subscribe(topic, qos=1)

    def on_message(c, u, m):
        if m.retain and not got:
            got.update(payload=m.payload.decode(),
                       expiry=getattr(m.properties, "MessageExpiryInterval", None),
                       retain=m.retain)
            done.set()
    c.on_connect, c.on_message = on_connect, on_message
    c.connect("127.0.0.1", port)
    c.loop_start()
    done.wait(timeout)
    c.loop_stop()
    c.disconnect()
    return dict(got) if got else None


class Sniffer:
    """A long-lived raw subscriber on '#', recording every delivery in order.

    Reconnects itself after a broker restart (paho loop_start auto-reconnect)."""

    def __init__(self, port, filt="composeio/#"):
        self.log = []                      # (monotonic, topic, payload, retain, expiry)
        self.lock = threading.Lock()
        self.connected = threading.Event()
        self.c = _client(f"qa-sniffer-{time.monotonic_ns()}")
        self.c.reconnect_delay_set(0.1, 0.5)

        def on_connect(c, u, f, rc, p=None):
            c.subscribe(filt, qos=1)
            self.connected.set()

        def on_disconnect(c, u, rc, p=None):
            self.connected.clear()

        def on_message(c, u, m):
            with self.lock:
                self.log.append((time.monotonic(), m.topic, m.payload.decode(),
                                 bool(m.retain),
                                 getattr(m.properties, "MessageExpiryInterval", None)))
        self.c.on_connect, self.c.on_message = on_connect, on_message
        self.c.on_disconnect = on_disconnect
        self.c.connect("127.0.0.1", port)
        self.c.loop_start()
        self.connected.wait(5)

    def entries(self, topic=None, retain=None):
        with self.lock:
            return [e for e in self.log if (topic is None or e[1] == topic)
                    and (retain is None or e[3] == retain)]

    def close(self):
        self.c.loop_stop()
        self.c.disconnect()


def wait_until(pred, timeout, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()
