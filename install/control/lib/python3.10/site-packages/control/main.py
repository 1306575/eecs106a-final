
import sys
import termios
import tty
import rclpy

from rclpy.node import Node
from std_srvs.srv import Trigger
from command_msgs.srv import Command


GOOD_BLOCK_MSG = "Good block found!"


class Command_Node(Node):

    def __init__(self):
        super().__init__('command')

        self.declare_parameter('commands', ['goto', 'probe', 'push'])
        self.declare_parameter('level', 5)
        self.declare_parameter('index', 2)

        self.status_client = self.create_client(
            Trigger, 'jenga_status'
        )

        while not self.status_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('Waiting for status service...')

        self.service_client = self.create_client(
            Command, 'jenga_command'
        )

        while not self.service_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('Waiting for command service...')

        self.last_status_msg = ""

    def send_request(self, command_type, block_level, block_index):

        request = Command.Request()
        request.command = command_type
        request.block_level = block_level
        request.block_index = block_index

        future = self.service_client.call_async(request)
        rclpy.spin_until_future_complete(self, future)

        return future.result()

    def send_command_and_wait(self, command_type, block_level, block_index):

        self.get_logger().info(
            f"Sending command: {command_type}"
        )

        # 1. Send movement command
        response = self.send_request(
            command_type,
            block_level,
            block_index
        )

        if response is None:
            self.get_logger().error("Command service failed")
            return False, "Command service failed"

        if not response.done:
            self.get_logger().error(
                f"{command_type} rejected by movement node"
            )
            return False, "Command rejected"

        # 2. Poll until movement node reports completion
        self.get_logger().info(
            f"Waiting for {command_type} to finish..."
        )

        while rclpy.ok():

            status_future = self.status_client.call_async(
                Trigger.Request()
            )

            rclpy.spin_until_future_complete(
                self, status_future
            )

            status_response = status_future.result()

            if status_response is None:
                self.get_logger().error(
                    "Failed to get movement status"
                )
                return False, "Status service failed"

            if status_response.success:

                message = status_response.message
                self.last_status_msg = message

                # Actual movement/execution failure
                if message.startswith("Failed"):
                    self.get_logger().error(
                        f"{command_type}: {message}"
                    )
                    return False, message

                self.get_logger().info(
                    f"{command_type} completed: {message}"
                )

                # Return the completion message separately
                # from whether the probe found a good block.
                return True, message

            # Command is still executing
            import time
            time.sleep(0.1)

        return False, "ROS shutdown"

    def get_single_keypress(self):
        """Wait for one keyboard character without requiring Enter."""

        if not sys.stdin.isatty():
            input("Press Enter to continue...")
            return

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)

        try:
            tty.setraw(fd)
            sys.stdout.write(
                "\nPress any letter to start the next cycle..."
            )
            sys.stdout.flush()

            sys.stdin.read(1)

        finally:
            termios.tcsetattr(
                fd, termios.TCSADRAIN, old_settings
            )
            print()

    def run_autonomous(self):

        # Persistent candidate queue.
        # Once a candidate is attempted, it is removed permanently.
        candidates = [
            # (2, 1),
            # (2, 2),
            # (2, 3),
            # (3, 1),
            # (3, 2),
            # (3, 3),
            (4, 1),
            (4, 2),
            (4, 3),
            (5, 1),
            (5, 2),
            (5, 3),
            (6, 1),
            (6, 2),
            (6, 3),
            (7, 1),
            (7, 2),
            (7, 3),
            (8, 1),
            (8, 2),
            (8, 3),
            (9, 1),
            (9, 2),
            (9, 3),
            (10, 1),
            (10, 2),
            (10, 3),
        ]

        self.get_logger().info(
            "Starting autonomous Jenga operation."
        )

        cycle = 1

        while rclpy.ok():

            self.get_logger().info(
                f"\n========== CYCLE {cycle} =========="
            )

            good_block_found = False

            # Keep trying candidates until a good block is found
            # or the candidate queue is exhausted.
            while candidates and rclpy.ok():

                # Remove candidate immediately so it cannot
                # be attempted again in a future cycle.
                level, index = candidates.pop(0)

                self.get_logger().info(
                    f"Testing Level {level}, Index {index}"
                )

                self.get_logger().info(
                    f"Remaining candidates: {candidates}"
                )

                # ----------------------------------
                # 1. GOTO
                # ----------------------------------

                success, message = self.send_command_and_wait(
                    "goto", level, index
                )

                if not success:
                    self.get_logger().error(
                        "GOTO failed. Stopping autonomous operation."
                    )
                    return

                # ----------------------------------
                # 2. PROBE
                # ----------------------------------

                success, message = self.send_command_and_wait(
                    "probe", level, index
                )

                if not success:
                    self.get_logger().error(
                        "PROBE execution failed. Stopping."
                    )
                    return

                # Bad candidate: try the next one.
                if message != GOOD_BLOCK_MSG:

                    self.get_logger().warn(
                        f"Level {level}, Index {index} rejected: "
                        f"{message}"
                    )

                    continue

                # ----------------------------------
                # 3. GOOD BLOCK FOUND: PUSH
                # ----------------------------------

                self.get_logger().info(
                    "Good block found! Attempting removal."
                )

                success, message = self.send_command_and_wait(
                    "push", level, index
                )

                if not success:
                    self.get_logger().error(
                        "PUSH failed. Stopping autonomous operation."
                    )
                    return

                self.get_logger().info(
                    f"Successfully pushed Level {level}, Index {index}"
                )

                good_block_found = True
                break

            # ----------------------------------
            # 4. NO MORE CANDIDATES
            # ----------------------------------

            if not good_block_found:

                self.get_logger().warn(
                    "No suitable blocks found. "
                    "All candidates have been exhausted."
                )

                # Return to observation/home pose before stopping.
                success, message = self.send_command_and_wait(
                    "home", 0, 0
                )

                if not success:
                    self.get_logger().error(
                        "Failed to return home."
                    )

                self.get_logger().info(
                    "Autonomous operation finished."
                )

                return

            # ----------------------------------
            # 5. RETURN HOME AFTER PUSH
            # ----------------------------------

            self.get_logger().info(
                "Returning home after successful push..."
            )

            success, message = self.send_command_and_wait(
                "home", 0, 0
            )

            if not success:
                self.get_logger().error(
                    "Failed to return home. Stopping."
                )
                return

            self.get_logger().info(
                "Robot is home and waiting for user input."
            )

            # ----------------------------------
            # 6. WAIT FOR USER
            # ----------------------------------

            if not candidates:
                self.get_logger().warn(
                    "No candidates remain for another cycle."
                )
                return

            self.get_single_keypress()

            cycle += 1

            self.get_logger().info(
                "User input received. Starting next cycle."
            )


def main(args=None):

    rclpy.init(args=args)

    node = Command_Node()

    try:
        node.run_autonomous()

    except KeyboardInterrupt:
        node.get_logger().info(
            "Keyboard interrupt received. Stopping."
        )

    finally:
        node.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()



# -----------------------------------------------------------------------------
# # ROS Libraries
# from std_srvs.srv import Trigger
# import sys
# import copy
# import rclpy
# from rclpy.node import Node
# from rclpy.action import ActionClient
# from rclpy.duration import Duration
# from rclpy.time import Time
# from control_msgs.action import FollowJointTrajectory
# from controller_manager_msgs.srv import SwitchController
# from geometry_msgs.msg import PointStamped
# from std_msgs.msg import Float32
# from moveit_msgs.msg import RobotTrajectory
# from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint
# from sensor_msgs.msg import JointState
# from tf2_ros import Buffer, TransformListener
# from scipy.spatial.transform import Rotation as R
# from command_msgs.srv import Command
# import numpy as np
# import time

# from planning.ik import IKPlanner

# # How far below wrist_3_link the fingertips are. Measure this on your gripper!
# # The IK targets are for wrist_3_link, so add this to where you want the fingertips to be.
# GRIPPER_LENGTH = 0.14
# PRE_GRASP_CLEARANCE = 0.1  # how far above the cube the fingertips start
# TABLE_CLEARANCE = 0.01  # never bring the fingertips (or the held cube) closer than this to the table

# BLOCK_HEIGHT = 0.025
# BLOCK_WIDTH = 0.04
# BLOCK_LENGTH = 0.119
# PULL_FROM = 0.11
# PULL_AMT = 0.1

# FORCE_THRESHOLD = 200000  # Placeholder: calibrate experimentally

# GOOD_BLOCK_MSG = "Good block found!"


# class Command_Node(Node):
#     def __init__(self):
#         super().__init__('command')

#         # Run-time parameters
#         self.declare_parameter('commands', ['goto', 'probe', 'push'])
#         self.declare_parameter('level', 5)
#         self.declare_parameter('index', 2)

#         self.tf_buffer = Buffer()
#         self.tf_listener = TransformListener(self.tf_buffer, self)

#         self.status_client = self.create_client(Trigger, 'jenga_status')

#         while not self.status_client.wait_for_service(timeout_sec=1.0):
#             self.get_logger().info('Waiting for status service...')

#         self.service_client = self.create_client(Command, 'jenga_command')
#         while not self.service_client.wait_for_service(timeout_sec=1.0):
#             self.get_logger().info('service not available, waiting again...')
#         self.request = Command.Request()

#         self.measured_force = None
#         self.last_status_msg = ""

#         self.force_sub = self.create_subscription(
#             Float32,
#             '/probe_force',
#             self.force_callback,
#             10
#         )
    
#     def force_callback(self, msg):
#         self.measured_force = msg.data
    
#     def send_request(self, command_type, block_level, block_index):
#         self.request.command = command_type
#         self.request.block_level = block_level
#         self.request.block_index = block_index
        
#         self.future = self.service_client.call_async(self.request)
#         rclpy.spin_until_future_complete(self, self.future)
#         return self.future.result()

#     def send_command_and_wait(self, command_type, block_level, block_index):

#         self.get_logger().info(f"Sending command: {command_type}")

#         # 1. Send the movement command
#         response = self.send_request(
#             command_type,
#             block_level,
#             block_index
#         )

#         if response is None:
#             self.get_logger().error("Command service failed")
#             return False

#         if not response.done:
#             # server was busy (or rejected it): the command never ran
#             self.get_logger().error(f"{command_type} was rejected by the movement node")
#             return False

#         # 2. Poll the movement node until command_done == True
#         self.get_logger().info(f"Waiting for {command_type} to finish...")

#         while rclpy.ok():

#             status_future = self.status_client.call_async(Trigger.Request())

#             rclpy.spin_until_future_complete(self, status_future)

#             status_response = status_future.result()

#             if status_response is None:
#                 self.get_logger().error("Failed to get movement status")
#                 return False

#             # if status_response.success:
#             #     self.last_status_msg = status_response.message
#             #     # self.get_logger().info(f"{command_type} completed!")
#             #     if status_response.message.startswith("Failed"):
#             #         self.get_logger().error(f"{command_type} {status_response.message}")
#             #         return False
#             #     self.get_logger().info(f"{command_type} completed!")
#             #     return True

#             if status_response.success:
#                 self.last_status_msg = status_response.message
#                 if status_response.message.startswith("Failed"):
#                     self.get_logger().error(f"{command_type} {status_response.message}")
#                     return False
#                 if command_type == "probe" and status_response.message != GOOD_BLOCK_MSG:
#                     self.get_logger().warn(f"probe: {status_response.message}")
#                     return False
#                 self.get_logger().info(f"{command_type} completed!")
#                 return True

#             # Wait briefly before polling again
#             time.sleep(0.1)
#             # rclpy.spin_once(self, timeout_sec=0.1)

#         return False
   

#     def evaluate_probe(self, measured_force):
#         """Determine whether a block is worth pushing."""

#         if measured_force < FORCE_THRESHOLD:
#             self.get_logger().info("Good block found!")
#             return True

#         self.get_logger().info("Block is too difficult. Trying next block.")
#         return False

#     def run_autonomous(self):

#         # Candidate blocks to investigate
#         candidates = [
#             (4, 1),
#             (4, 2),
#             (4, 3),
#             (6, 1),
#             (6, 2),
#             (6, 3),
#         ]

#         # Start at home
#         #self.execute_and_wait("home", 0, 0)

#         for level, index in candidates:

#             self.get_logger().info(
#                 f"Testing block: Level {level}, Index {index}"
#             )

#             # Move to candidate
#             self.send_command_and_wait("goto", level, index)

#             # Probe candidate
#             probe_result = self.send_command_and_wait(
#                 "probe", level, index
#             )

#             if probe_result is None:
#                 self.get_logger().error("Probe failed.")
#                 return


#             # Evaluate block
#             if probe_result:

#                 # Push block
#                 self.send_command_and_wait("push", level, index)

#                 # Return home
#                 self.execute_and_wait("home", level, index)

#                 self.get_logger().info(
#                     "Successfully pushed a block. Finished!"
#                 )
#                 return

#         self.get_logger().warn("No suitable blocks found.")
#         self.execute_and_wait("home", level, index)


# def main(args=None):

#     rclpy.init(args=args)
#     node = Command_Node()


#     commands = list(node.get_parameter('commands').value)
#     level = node.get_parameter('level').value
#     index = node.get_parameter('index').value
#     node.get_logger().info(f"Running {commands} on level {level}, index {index}")
#     # stop the sequence at the first step that fails
#     for cmd in commands:
#         if not node.send_command_and_wait(cmd, level, index):
#             print(f"Stopped: {cmd} failed")
#             break
#     else:
#         print("All commands completed!")
    
#     # node.run_autonomous()
    
#     node.destroy_node()
#     rclpy.shutdown()



# if __name__ == '__main__':
#     main()
