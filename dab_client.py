from time import sleep
from threading import Lock
from paho.mqtt.properties import Properties
from paho.mqtt.packettypes import PacketTypes 
import paho.mqtt.client as mqtt
import json
import socket
import threading
import time
import uuid
from logger import LOGGER 

METRICS_TIMES = 5

class DabClient:
    def __init__(self):
        self.__lock = Lock()
        self.__lock.acquire()
        self.__client = mqtt.Client("mqtt5_client",protocol=mqtt.MQTTv5)
        self.__metrics_count = 0
        self.__response_chunks = []
        self.__response_dic = {}
        self.__code = -1
        self._broker_address = None
        self._broker_port = None

    def __on_message(self, client, userdata, message):
        self.__response_dic = json.loads(message.payload)
        self.__response_chunks.append(self.__response_dic)
        if self.__lock.locked():
            self.__lock.release()
        try:
            self.__code = self.__response_dic['status']
        except:
            self.__code = -1

    def get_response_chunk(self):
        return self.__response_chunks.pop(0) if self.__response_chunks else None

    def __on_message_metrics(self, client, userdata, message):
        if not message.payload:
            return

        metrics_response = json.loads(message.payload)
        if self.__metrics_count < METRICS_TIMES:
            self.__metrics_count += 1
            logger = getattr(self, "logger", LOGGER)
            logger.info(f"{metrics_response}")
        else:
            self.__metrics_state = True
            self.__lock.release()

    def disconnect(self):
        self._close_client(self.__client)

    def connect(self,broker_address,broker_port):
        # Connection errors are left to the caller, which owns the CLI output
        self._broker_address = broker_address
        self._broker_port = broker_port
        self.__client.reconnect_delay_set(min_delay=1, max_delay=5)
        self.__client.connect(broker_address, port=broker_port)
        self.__client.loop_start()

    @staticmethod
    def _close_client(client, join_timeout: float = 0.5):
        """Best-effort disconnect/stop without blocking indefinitely on a stuck socket."""
        def _shutdown():
            for method in ("disconnect", "loop_stop"):
                try:
                    getattr(client, method)()
                except Exception:
                    pass

        closer = threading.Thread(target=_shutdown, daemon=True)
        closer.start()
        closer.join(timeout=join_timeout)

    def ensure_connected(self, timeout: float = 3.0, force: bool = False) -> bool:
        """Ensure the MQTT client has a live broker connection within ``timeout`` seconds.

        When ``force=True``, opens a fresh MQTT connection after verifying TCP
        reachability so silent half-open TCP sockets (common when an on-device
        broker loses AC power) do not mask recovery.
        """
        if not force and self.__client.is_connected():
            return True
        if not self._broker_address or not self._broker_port:
            return False

        old_client = self.__client
        closed_old = False
        if force and old_client.is_connected():
            # Tear down the stale/half-open socket immediately so paho-mqtt's network
            # thread does not later crash with unhandled ETIMEDOUT while device boots.
            self._close_client(old_client)
            closed_old = True

        deadline = time.monotonic() + max(0.2, float(timeout))
        probe_timeout = max(0.2, min(float(timeout), 2.0))
        try:
            with socket.create_connection((self._broker_address, self._broker_port), timeout=probe_timeout):
                pass
        except OSError:
            return False

        new_client = mqtt.Client(f"mqtt5_client_{uuid.uuid4().hex[:8]}", protocol=mqtt.MQTTv5)
        new_client.reconnect_delay_set(min_delay=1, max_delay=5)
        try:
            new_client.connect(self._broker_address, port=self._broker_port)
            new_client.loop_start()
        except Exception:
            self._close_client(new_client)
            return False

        while time.monotonic() < deadline:
            if new_client.is_connected():
                self.__client = new_client
                if not closed_old:
                    self._close_client(old_client)
                return True
            sleep(0.1)

        self._close_client(new_client)
        return False

    def request(self,device_id,operation,msg="{}",timeout=90):
        # Send request and block until get the response or timeout
        topic = "dab/" + device_id+"/" + operation
        response_topic = f"dab/_response/{uuid.uuid4().hex}"
        self.__response_chunks.clear()
        self.__response_dic = {}
        self.__code = -1

        if not self.__lock.locked():
            self.__lock.acquire()

        def _on_response(client, userdata, message):
            self.__on_message(client, userdata, message)

        self.__client.message_callback_add(response_topic, _on_response)
        self.__client.subscribe(response_topic)
        properties=Properties(PacketTypes.PUBLISH)
        properties.ResponseTopic=response_topic
        self.__client.publish(topic,msg,properties=properties)
        if not (self.__lock.acquire(timeout = timeout)):
            self.__code = 100
        try:
            self.__client.message_callback_remove(response_topic)
        except:
            pass
        self.__client.unsubscribe(response_topic)
        
    def response(self):
        if((self.__code != -1) and (self.__code != 100)):
            return json.dumps(self.__response_dic, indent=2)
        else:
            return ""

    def subscribe_metrics(self, device_id, operation):
        self.__metrics_state = False
        self.__metrics_count = 0
        response_topic = "dab/" + device_id+"/" + operation
        self.__client.subscribe(response_topic)
        self.__client.on_message = self.__on_message_metrics
        if not (self.__lock.acquire(timeout = 30)):
            self.__metrics_state = False

    def unsubscribe_metrics(self, device_id, operation):
        response_topic = "dab/" + device_id+"/" + operation
        self.__client.unsubscribe(response_topic)
    
    def last_metrics_state(self):
        return self.__metrics_state

    def last_error_code(self):
        return self.__code
    
    def last_error_msg(self):
        logger = getattr(self, "logger", LOGGER)
        if (self.__code == -1):
            logger.warn("Unknown error")
        elif (self.__code == 100):
            logger.warn("Timeout")
        elif (self.__code == 400):
            logger.warn("Request invalid or malformed")
        elif (self.__code == 500):
            logger.error("Internal error")
        elif (self.__code == 501):
            logger.warn("Not implemented")

    # ---- Minimal discovery compatible with callers passing attempts + wait_seconds ----
    def discover_devices(self, attempts: int = 1, wait_seconds: float = 1.0):
        """
        Broadcasts to 'dab/discovery' and collects responses on a unique response topic.
        Compatible with callers that pass attempts + wait_seconds.
        Returns: [{"deviceId": "<id>", "ip": "<ip or None>"}]
        """
        resp_topic = f"dab/_response/discovery/{uuid.uuid4().hex}"
        found = {}

        def _on_disc(_c, _u, msg):
            try:
                d = json.loads(msg.payload.decode("utf-8"))
                dev = d.get("deviceId") or d.get("device_id")
                ip  = d.get("ip") or d.get("ipAddress")
                if dev and dev not in found:
                    found[dev] = {"deviceId": dev, "ip": ip}
                elif dev and ip and not found[dev].get("ip"):
                    found[dev]["ip"] = ip
            except:
                pass

        self.__client.message_callback_add(resp_topic, _on_disc)
        self.__client.subscribe(resp_topic)

        props = Properties(PacketTypes.PUBLISH)
        props.ResponseTopic = resp_topic
        payload = "{}"

        n = 1 if attempts is None else max(1, int(attempts))
        for _ in range(n):
            self.__client.publish("dab/discovery", payload, properties=props)
            sleep(max(0.2, float(wait_seconds)))

        try:
            self.__client.message_callback_remove(resp_topic)
        except:
            pass
        self.__client.unsubscribe(resp_topic)
        return list(found.values())
