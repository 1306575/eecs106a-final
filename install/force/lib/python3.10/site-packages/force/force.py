
#!/usr/bin/env python3

import serial
import rclpy

from rclpy.node import Node
from std_msgs.msg import Int32


class SerialReader(Node):

    def __init__(self):
        super().__init__('serial_reader')

        # Parameters
        self.declare_parameter('port', '/dev/tty54')
        self.declare_parameter('baudrate', 115200)
        self.declare_parameter('topic', '/force')

        port = self.get_parameter('port').value
        baudrate = self.get_parameter('baudrate').value
        topic = self.get_parameter('topic').value

        # Serial connection
        try:
            self.ser = serial.Serial(
                port=port,
                baudrate=baudrate,
                timeout=0.1
            )
            self.get_logger().info(
                f'Connected to ESP32 on {port} at {baudrate} baud'
            )

        except serial.SerialException as e:
            self.get_logger().error(f'Serial connection failed: {e}')
            raise

        # ROS 2 publisher
        self.publisher = self.create_publisher(
            Int32,
            topic,
            10
        )

        # Timer to read serial data
        self.timer = self.create_timer(0.01, self.read_serial)

    def read_serial(self):

        if not self.ser.is_open:
            return

        try:
            # Read one line from ESP32
            line = self.ser.readline().decode(
                'utf-8',
                errors='ignore'
            ).strip()

            if not line:
                return

            # Convert received data to integer
            value = int(line)

            # Publish ROS message
            msg = Int32()
            msg.data = value

            self.publisher.publish(msg)

            self.get_logger().info(f'Published: {value}')

        except ValueError:
            self.get_logger().warning(
                f'Invalid integer received: {line}'
            )

        except serial.SerialException as e:
            self.get_logger().error(f'Serial read error: {e}')

    def destroy_node(self):
        if self.ser.is_open:
            self.ser.close()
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
