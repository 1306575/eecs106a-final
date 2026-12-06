# ROS Libraries
from std_srvs.srv import Trigger
import sys
import copy
import rclpy
from rclpy.node import Node
from rclpy.action import ActionClient
from rclpy.duration import Duration
from rclpy.time import Time
from control_msgs.action import FollowJointTrajectory
from controller_manager_msgs.srv import SwitchController
from geometry_msgs.msg import PointStamped
from std_msgs.msg import Float32
from moveit_msgs.msg import RobotTrajectory
from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint
from sensor_msgs.msg import JointState
from tf2_ros import Buffer, TransformListener
from scipy.spatial.transform import Rotation as R
from command_msgs.srv import Command
import numpy as np
import time

from planning.ik import IKPlanner

# How far below wrist_3_link the fingertips are. Measure this on your gripper!
# The IK targets are for wrist_3_link, so add this to where you want the fingertips to be.
GRIPPER_LENGTH = 0.14
PRE_GRASP_CLEARANCE = 0.1  # how far above the cube the fingertips start
TABLE_CLEARANCE = 0.01  # never bring the fingertips (or the held cube) closer than this to the table

BLOCK_HEIGHT = 0.025
BLOCK_WIDTH = 0.04
BLOCK_LENGTH = 0.119
PULL_FROM = 0.11
PULL_AMT = 0.1

class Command_Node(Node):
    def __init__(self):
        super().__init__('command')

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.status_client = self.create_client(Trigger, 'jenga_status')

        while not self.status_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('Waiting for status service...')

        self.service_client = self.create_client(Command, 'jenga_command')
        while not self.service_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('service not available, waiting again...')
        self.request = Command.Request()

        self.current_state = None

    def send_request(self, command_type, block_level, block_index):
        self.request.command = command_type
        self.request.block_level = block_level
        self.request.block_index = block_index
        
        self.future = self.service_client.call_async(self.request)
        rclpy.spin_until_future_complete(self, self.future)
        return self.future.result()

    def send_command_and_wait(self, command_type, block_level, block_index):

        self.get_logger().info(f"Sending command: {command_type}")

        # 1. Send the movement command
        response = self.send_request(
            command_type,
            block_level,
            block_index
        )

        if response is None:
            self.get_logger().error("Command service failed")
            return False

        if not response.done:
            # server was busy (or rejected it): the command never ran
            self.get_logger().error(f"{command_type} was rejected by the movement node")
            return False

        # 2. Poll the movement node until command_done == True
        self.get_logger().info(f"Waiting for {command_type} to finish...")

        while rclpy.ok():

            status_future = self.status_client.call_async(Trigger.Request())

            rclpy.spin_until_future_complete(self, status_future)

            status_response = status_future.result()

            if status_response is None:
                self.get_logger().error("Failed to get movement status")
                return False

            if status_response.success:
                # self.get_logger().info(f"{command_type} completed!")
                if status_response.message.startswith("Failed"):
                    self.get_logger().error(f"{command_type} {status_response.message}")
                    return False
                self.get_logger().info(f"{command_type} completed!")
                return True

            # Wait briefly before polling again
            time.sleep(0.1)
            # rclpy.spin_once(self, timeout_sec=0.1)

        return False


def main(args=None):

    rclpy.init(args=args)
    node = Command_Node()

    # node.send_command_and_wait("goto", 3, 3)

    # node.send_command_and_wait("push", 3, 3)

    # node.send_command_and_wait("home", 3, 3)

    # print("All commands completed!")

    # stop the sequence at the first step that fails
    for cmd in ["goto", "push", "home"]:
        if not node.send_command_and_wait(cmd, 3, 3):
            print(f"Stopped: {cmd} failed")
            break
    else:
        print("All commands completed!")
    node.destroy_node()
    rclpy.shutdown()



if __name__ == '__main__':
    main()
