
#!/usr/bin/env python3

import serial
import rclpy

from rclpy.node import Node
from std_msgs.msg import Int32
import time
from websockets.sync.client import connect
from websockets.exceptions import WebSocketException

URL = "wss://irrigation-detector-trunk-surveillance.trycloudflare.com"


class SerialReader(Node):

    def __init__(self):
        super().__init__('serial_reader')

        self.declare_parameter('topic', '/force')

        topic = self.get_parameter('topic').value


        # ROS 2 publisher
        self.publisher = self.create_publisher(
            Int32,
            topic,
            10
        )

        # Timer to read serial data
        self.timer = self.create_timer(0.01, self.read_serial)

    def read_serial(self):
        try:
            while True:
                try:
                    print("Connecting...", flush=True)

                    with connect(URL) as ws:
                        print("Connected!", flush=True)

                        while True:
                            msg = Int32()
                            msg.data = int(ws.recv())
                            print(msg.data, flush=True)
                            self.publisher.publish(msg)

                except (WebSocketException, OSError, TimeoutError) as e:
                    print(f"Connection lost: {e}")
                    print("Reconnecting in 1 second...")
                    time.sleep(1)

        except KeyboardInterrupt:
            print("\nClient stopped.")

    def destroy_node(self):
        # if self.ser.is_open:
        #     self.ser.close()
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)

    node = SerialReader()

    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
