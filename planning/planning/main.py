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
from std_msgs.msg import Int32
from command_msgs.srv import Command
from action_msgs.msg import GoalStatus
import numpy as np
# import time


from planning.ik import IKPlanner

TAPE_SETTLE_SEC = 1.0  # wait this long after getting back to the start pose before trusting /tape_pose

# How far below wrist_3_link the fingertips are. Measure this on your gripper!
# The IK targets are for wrist_3_link, so add this to where you want the fingertips to be.
GRIPPER_LENGTH = 0.185 + 0.01 

Y_OFFSET = 0.0
PRE_GRASP_CLEARANCE = 0.1  # how far above the cube the fingertips start
TABLE_CLEARANCE = 0.01  # never bring the fingertips (or the held cube) closer than this to the table

BLOCK_HEIGHT = 0.025
BLOCK_WIDTH = 0.04
BLOCK_LENGTH = 0.119
PULL_FROM = 0.11
PULL_AMT = 0.1
PUSHER_LENGTH = 0.16375
PUSH = BLOCK_LENGTH + 0.020

FORCE_THRESHOLD = 170000 + 10000
NO_FORCE_THRESHOLD = 115000 + 10000

class UR7e_Movement(Node):
    def __init__(self):
        super().__init__('cube_grasp')
        self.declare_parameter('gripper_length', GRIPPER_LENGTH)
        self.declare_parameter('push_distance', PUSH)
        self.declare_parameter('force_threshold', FORCE_THRESHOLD)
        self.declare_parameter('no_force_threshold', NO_FORCE_THRESHOLD)

        self.gripper_length = self.get_parameter('gripper_length').value
        self.push_distance = self.get_parameter('push_distance').value
        self.force_threshold = self.get_parameter('force_threshold').value
        self.no_force_threshold = self.get_parameter('no_force_threshold').value
        self.get_logger().info(
            f"gripper_length={self.gripper_length}, push_distance={self.push_distance}, "
            f"force_threshold={self.force_threshold}, no_force_threshold={self.no_force_threshold}"
        )

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.joint_state_sub = self.create_subscription(JointState, '/joint_states', self.joint_state_callback, 1)
        self.command_client = self.create_service(Command, 'jenga_command', self.command_callback)

        self.command_done = True
        self.status_msg = "Done"

        self.status_service = self.create_service(
            Trigger,
            'jenga_status',
            self.status_callback
        )

        self.exec_ac = ActionClient(
            self, FollowJointTrajectory,
            '/scaled_joint_trajectory_controller/follow_joint_trajectory'
        )

        self.force_sub = self.create_subscription(Int32, '/force', self.force_callback, 1)

        self.force_pub = self.create_publisher(
            Float32,
            '/probe_force',
            10
        )

        self.current_force = None
        self.max_force = 0
        self.valid_block = False

        self.measured_force = None

        self.gripper_cli = self.create_client(Trigger, '/toggle_gripper')
        self.switch_cli = self.create_client(SwitchController, '/controller_manager/switch_controller')

        self.tower_pos = None
        self.tower_rot = None
        self.block_level = None
        self.block_index = None

        # self.probe_active = False
        # self.probe_step = 0
        # self.probe_tries = 0
        # self.probe_start_x = None

        rot_matrix = np.array([[0, -1, 0],
                                [-1 ,0, 0],
                                [0, 0, -1]])
        self.quat = R.from_matrix(rot_matrix).as_quat()
        print(self.quat)

        


        self.probe_start_joints = None
        self.probe_returning_home = False
        self.probe_result_message = ""

        self.probe_active = False
        self.probe_overforce = False
        self.probe_force_seen = False
        self.active_goal_handle = None

        self.home_pose = None
        
        self.joint_state = None
        self.start_joints = None  # where you free drove the robot to, recorded on startup

        self.ik_planner = IKPlanner()

        self.job_queue = [] # Entries should be of type either JointState, String('toggle_grip') or String('find_tape')

        # after free driving, the trajectory controller might not be the active one anymore
        self._switch_to_trajectory_controller()

    def force_callback(self, msg):
        self.current_force = msg.data

        if msg.data > self.max_force:
            self.max_force = msg.data

        if not self.probe_active:
            return

        # Record whether we encountered resistance
        if msg.data > self.no_force_threshold:
            self.probe_force_seen = True

        # Cancel immediately if force is too high
        if msg.data > self.force_threshold:
            if not self.probe_overforce:
                self.get_logger().warn(
                    f"Force threshold exceeded: {msg.data}. Cancelling probe!"
                )

                self.probe_overforce = True

                if self.active_goal_handle is not None:
                    self.active_goal_handle.cancel_goal_async()
        
    def status_callback(self, request, response):
        response.success = self.command_done
        # response.message = "Done" if self.command_done else "Executing"
        response.message = self.status_msg
        return response

    def joint_state_callback(self, msg: JointState):
        self.joint_state = msg
        if self.start_joints is None:
            self.start_joints = copy.deepcopy(msg)
            self.get_logger().info('Recorded the start pose')

        if self.home_pose is None:
            self.home_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))

            wrist_3_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
                    
            print(wrist_3_pose.transform.rotation)

    def command_callback(self, request, response):
        if not self.command_done:
            self.get_logger().warn(f"Busy, rejecting '{request.command}'")
            response.done = False
            return response

        self.command_done = False
        
        current_command = request.command
        self.status_msg = f"Executing {current_command}"
        self.job_queue.clear()
        self._reset_probe_state()
        try:
            if current_command == "pull":
                self.pull_callback(request.block_level, request.block_index)
            elif current_command == "push":
                self.push_callback(request.block_level, request.block_index)
            elif current_command == "probe":
                self.probe_callback(request.block_level, request.block_index)
            elif current_command == "goto":
                self.go_to_callback(request.block_level, request.block_index)
            elif current_command == "home":
                self.home_callback()
            elif current_command == "calib":
                self.calibrate_callback()
            else:
                self._abort(f"unknown command '{current_command}'")
        except Exception as e:
            # e.g. lookup_transform fails because the tag is not visible
            self._abort(f"{current_command} raised {type(e).__name__}: {e}")
        response.done = True
        return response

    def go_to_callback(self, block_level, block_index):
        #moves to the "action position" for a given block
        if self.tower_pos is None:
            tower_pose = self.tf_buffer.lookup_transform("base_link", "jenga", Time(), timeout=Duration(seconds=0.5))
            self.tower_pos = tower_pose.transform.translation
            self.tower_rot = tower_pose.transform.rotation
    
        self.block_level = block_level
        self.block_index = block_index

        wrist_3_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
        current_x = wrist_3_pose.transform.translation.x
        current_y = wrist_3_pose.transform.translation.y
        current_z = wrist_3_pose.transform.translation.z

        current_rot = wrist_3_pose.transform.rotation.x

        # /cube_pose is the middle of the cube, and /cube_height is how tall it is
        x, y, z = self.tower_pos.x, self.tower_pos.y, self.tower_pos.z

        if block_level % 2 == 0:
            block_x = x - PUSHER_LENGTH - (BLOCK_LENGTH/2) - 0.02
            block_y = (y - 1.5 * BLOCK_WIDTH) + (self.block_index - 0.5) * BLOCK_WIDTH + Y_OFFSET
            block_z = -0.208 + (self.block_level - 0.5) * BLOCK_HEIGHT
            self.get_logger().info(f'Tower at ({x:.3f}, {y:.3f}, {z:.3f})')

            if current_rot > 0.5:
                go_up = self.ik_planner.compute_ik(self.joint_state, current_x, current_y, self.home_pose.transform.translation.z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
                self.job_queue.append([go_up, 1.0, 1.0])
                rotate = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, self.home_pose.transform.translation.z)
                self.job_queue.append([rotate, 1.0, 1.0])
            
            #Move to X, Y, but remain high Z
            pre_grasp_ik_tall = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, current_z)
            self.job_queue.append([pre_grasp_ik_tall, 1.0, 1.0])

            #Move to grasp height
            grasp_height = block_z + self.gripper_length
            grasp_ik = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, grasp_height)
            self.job_queue.append([grasp_ik, 1.0, 1.0])
        else:
            block_x = (x - 1.5 * BLOCK_WIDTH) + (self.block_index - 0.5) * BLOCK_WIDTH
            block_y = y - PUSHER_LENGTH - (BLOCK_LENGTH/2) - 0.02
            block_z = -0.208 + (self.block_level - 0.5) * BLOCK_HEIGHT


            if current_rot < 0.5:
                go_up = self.ik_planner.compute_ik(self.joint_state, current_x, current_y, self.home_pose.transform.translation.z)
                self.job_queue.append([go_up, 1.0, 1.0])
                rotate = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, self.home_pose.transform.translation.z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
                self.job_queue.append([rotate, 1.0, 1.0])

            pre_grasp_ik_tall = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
            self.job_queue.append([pre_grasp_ik_tall, 1.0, 1.0])

            #Move to grasp height
            grasp_height = block_z + self.gripper_length
            grasp_ik = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, grasp_height, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
            self.job_queue.append([grasp_ik, 1.0, 1.0])

        self.execute_jobs()

    def calibrate_callback(self):
        desired_pose = self.tf_buffer.lookup_transform("base_link", "ar_marker_1", Time(), timeout=Duration(seconds=0.5))
        x = desired_pose.transform.translation.x
        y = desired_pose.transform.translation.y
        z = desired_pose.transform.translation.z

        ik = self.ik_planner.compute_ik(self.joint_state, x, y, z + 0.05 + self.gripper_length)

        self.job_queue.append([ik, 1.0, 1.0])

        self.execute_jobs()

    def push_callback(self, block_level, block_index):
        #push all the way in, and then pull back to home
        
        current_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
        current_x = current_pose.transform.translation.x
        current_y = current_pose.transform.translation.y
        current_z = current_pose.transform.translation.z

        if block_level % 2 == 0:
            #push
            push_ik = self.ik_planner.compute_ik(self.joint_state, current_x + self.push_distance, current_y, current_z)
            self.job_queue.append([push_ik, 0.2, 1.0])

            if block_index == 1:
                push_ik_2 = self.ik_planner.compute_ik(self.joint_state, current_x + self.push_distance, current_y - BLOCK_WIDTH, current_z)
                self.job_queue.append([push_ik_2, 0.2, 1.0])
            elif block_index == 3:
                push_ik_2 = self.ik_planner.compute_ik(self.joint_state, current_x + self.push_distance, current_y + BLOCK_WIDTH, current_z)
                self.job_queue.append([push_ik_2, 0.2, 1.0])

            #pull_out
            return_ik = self.ik_planner.compute_ik(self.joint_state, current_x, current_y, current_z)
            self.job_queue.append([return_ik, 1.0, 1.0])
        else:
            #push
            push_ik = self.ik_planner.compute_ik(self.joint_state, current_x, current_y + self.push_distance, current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
            self.job_queue.append([push_ik, 0.2, 1.0])

            if block_index == 1:
                push_ik_2 = self.ik_planner.compute_ik(self.joint_state, current_x - BLOCK_WIDTH, current_y + self.push_distance, current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
                self.job_queue.append([push_ik_2, 0.2, 1.0])
            elif block_index == 3:
                push_ik_2 = self.ik_planner.compute_ik(self.joint_state, current_x + BLOCK_WIDTH, current_y + self.push_distance, current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
                self.job_queue.append([push_ik_2, 0.2, 1.0])

            #pull_out
            return_ik = self.ik_planner.compute_ik(self.joint_state, current_x, current_y, current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3])
            self.job_queue.append([return_ik, 1.0, 1.0])

        self.execute_jobs()

    def probe_callback(self, block_level, block_index):
        self.probe_start_joints = copy.deepcopy(self.joint_state)


        current_pose = self.tf_buffer.lookup_transform(
            "base_link",
            "wrist_3_link",
            Time(),
            timeout=Duration(seconds=0.5)
        )

        current_x = current_pose.transform.translation.x
        current_y = current_pose.transform.translation.y
        current_z = current_pose.transform.translation.z

        # Reset probe state
        self.max_force = 0
        self.probe_force_seen = False
        self.probe_overforce = False
        self.probe_active = True
        self.active_goal_handle = None

        # Plan a continuous 50 mm push
        target_x = current_x + 0.030
        target_y = current_y + 0.030

        if block_level % 2 == 0:
            ik = self.ik_planner.compute_ik(
                self.joint_state,
                target_x,
                current_y,
                current_z
            )
        else:
            ik = self.ik_planner.compute_ik(
                self.joint_state,
                current_x,
                target_y,
                current_z, self.quat[0], self.quat[1], self.quat[2], self.quat[3]
            )

        if ik is None:
            self.probe_active = False
            self._abort("Probe IK failed")
            return

        self.get_logger().info("Starting 50 mm probe...")

        self.job_queue.append([ik, 0.1, 1.0])
        self.execute_jobs()

    def return_home_after_probe(self, valid, message):
        self.valid_block = valid
        self.probe_active = False
        self.probe_overforce = False
        self.probe_returning_home = True
        self.probe_result_message = message

        self.get_logger().info(message)
        self.get_logger().info("Returning to probe starting position...")

        self.job_queue.clear()
        self.job_queue.append([self.probe_start_joints, 1.0, 1.0])
        self.execute_jobs()
    
    # def probe_callback(self):

    #     current_pose = self.tf_buffer.lookup_transform(
    #         "base_link",
    #         "wrist_3_link",
    #         Time(),
    #         timeout=Duration(seconds=0.5)
    #     )

    #     self.probe_start_x = current_pose.transform.translation.x
    #     self.probe_y = current_pose.transform.translation.y
    #     self.probe_z = current_pose.transform.translation.z

    #     self.probe_step = 0
    #     self.probe_tries = 0
    #     self.probe_active = True

    #     self._start_probe_step()


    # def _start_probe_step(self):

    #     if self.probe_step >= 20:
    #         self.valid_block = False
    #         self._finish_command()
    #         return

    #     # Reset force before starting the next movement
    #     self.max_force = 0

    #     target_x = self.probe_start_x + (
    #         (self.probe_step + 1) * 0.001
    #     )

    #     ik = self.ik_planner.compute_ik(
    #         self.joint_state,
    #         target_x,
    #         self.probe_y,
    #         self.probe_z
    #     )

    #     if ik is None:
    #         self.probe_active = False
    #         self._abort("Probe IK failed")
    #         return

    #     self.job_queue.append([ik, 0.01, 1.0])
    #     self.execute_jobs()


    # def _evaluate_probe_step(self):

    #     measured_force = self.max_force

    #     self.get_logger().info(
    #         f"Probe step {self.probe_step + 1}: "
    #         f"max force = {measured_force}"
    #     )

    #     if measured_force > FORCE_THRESHOLD:
    #         self.get_logger().info("Block is too difficult.")
    #         self.valid_block = False
    #         self.probe_active = False
    #         self._finish_command()
    #         return

    #     elif measured_force > NO_FORCE_THRESHOLD:
    #         self.probe_tries += 1

    #         if self.probe_tries > 2:
    #             self.get_logger().info("Good block found!")
    #             self.valid_block = True
    #             self.probe_active = False
    #             self._finish_command()
    #             return

    #     self.probe_step += 1

    #     # Start the next 1 mm movement
    #     self._start_probe_step()


    # def probe_callback(self):
    #     #probes a given block

    #     current_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
    #     current_x = current_pose.transform.translation.x
    #     current_y = current_pose.transform.translation.y
    #     current_z = current_pose.transform.translation.z

    #     tries = 0

    #     for i in range(20):
    #         self.max_force = 0
    #         ik = self.ik_planner.compute_ik(self.joint_state, current_x + ((i+1) * 0.001), current_y, current_z)
    #         self.job_queue.append([ik, 0.01, 1.0])

    #         self.command_done = False
    #         self.execute_jobs()

    #         while not self.command_done:
    #             rclpy.spin_once(self)

    #         print(f"move {i}, max force {self.max_force}")

    #         if self.max_force > FORCE_THRESHOLD:
    #             self.valid_block = False
    #             return False
    #         elif self.max_force > NO_FORCE_THRESHOLD:
    #             if tries > 2:
    #                 self.valid_block = True
    #                 return True
    #             tries = tries + 1

    #     self.valid_block = False
    #     return False

    def home_callback(self):
        #moves back to the observation/home pose
        
        current_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
        current_x = current_pose.transform.translation.x
        current_y = current_pose.transform.translation.y
        current_z = current_pose.transform.translation.z

        high_ik = self.ik_planner.compute_ik(self.joint_state, current_x, current_y, self.home_pose.transform.translation.z)
        self.job_queue.append([high_ik, 1.0, 1.0])

        self.job_queue.append([self.start_joints, 1.0, 1.0])

        self.execute_jobs()    

    def pull_callback(self, block_level, block_index):
        # Reuse the tower pose from goto if we have one (the camera may not see the tag
        # anymore after goto moved the arm); otherwise look it up now.
        if self.tower_pos is None:
            tower_pose = self.tf_buffer.lookup_transform("base_link", "jenga", Time(), timeout=Duration(seconds=0.5))
            self.tower_pos = tower_pose.transform.translation
            self.tower_rot = tower_pose.transform.rotation
        self.block_level = block_level
        self.block_index = block_index
        # /cube_pose is the middle of the cube, and /cube_height is how tall it is
        x, y, z = self.tower_pos.x, self.tower_pos.y, self.tower_pos.z
        block_x = x - PULL_FROM
        block_y = (y - 1.5 * BLOCK_WIDTH) + (self.block_index - 0.5) * BLOCK_WIDTH
        block_z = z + (self.block_level - 0.5) * BLOCK_HEIGHT
        self.get_logger().info(f'Tower at ({x:.3f}, {y:.3f}, {z:.3f})')

        # -----------------------------------------------------------
        # TODO: In the following section you will add joint angles to the job queue.
        # Entries of the job queue should be of type either JointState, String('toggle_grip') or String('find_tape')
        # Think about you will leverage the IK planner to get joint configurations for the cube grasping task.
        # To understand how the queue works, refer to the execute_jobs() function below.
        # -----------------------------------------------------------

        #Move to the block X and Y, but remain at high Z
        wrist_3_pose = self.tf_buffer.lookup_transform("base_link", "wrist_3_link", Time(), timeout=Duration(seconds=0.5))
        current_z = wrist_3_pose.transform.translation.z
        pre_grasp_ik_tall = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, current_z)
        self.job_queue.append([pre_grasp_ik_tall, 1.0, 1.0])

        #Rotate the grasper so that it can grab the block
        rot_matrix = np.array([[0, -1, 0],
                               [-1 ,0, 0],
                               [0, 0, -1]])
        quat = R.from_matrix(rot_matrix).as_quat()
        print(quat)
        pre_grasp_ik_tall_rotate =  self.ik_planner.compute_ik(self.joint_state, block_x, block_y, current_z, quat[0], quat[1], quat[2], quat[3])
        self.job_queue.append([pre_grasp_ik_tall_rotate, 1.0, 1.0])

        #Move to the block X and block Y, and a Z that is PRE_GRASP_CLEARANCE above Z
        true_z = self.gripper_length + PRE_GRASP_CLEARANCE + block_z
        pre_grasp_ik = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, true_z, quat[0], quat[1], quat[2], quat[3])
        self.job_queue.append([pre_grasp_ik, 1.0, 1.0])

        #Move to grasp height
        grasp_height = block_z + self.gripper_length
        grasp_ik = self.ik_planner.compute_ik(self.joint_state, block_x, block_y, grasp_height, quat[0], quat[1], quat[2], quat[3])
        self.job_queue.append([grasp_ik, 1.0, 1.0])

        #Close the gripper. See job_queue entries defined in init above for how to add this action.
        self.job_queue.append('toggle_grip')

        #Pull the block out
        pull_x = block_x - PULL_AMT
        post_grasp_ik = self.ik_planner.compute_ik(self.joint_state, pull_x, block_y, grasp_height, quat[0], quat[1], quat[2], quat[3])
        self.job_queue.append([post_grasp_ik, 0.1, 1.0])

        #Go back to high Z
        self.job_queue.append([pre_grasp_ik_tall, 1.0, 1.0])

        #Go back to the start pose (self.start_joints) so the camera can see the table again
        self.job_queue.append([self.start_joints, 1.0, 1.0])

        self.execute_jobs()


    def execute_jobs(self):
        if not self.job_queue:
            self.get_logger().info("All jobs completed.")
            #rclpy.shutdown()
            # self.command_done = Truee
            self._finish_command()
            return

        self.get_logger().info(f"Executing job queue, {len(self.job_queue)} jobs remaining.")
        next_job = self.job_queue.pop(0)

        if next_job == 'toggle_grip':
            self.get_logger().info("Toggling gripper")
            self._toggle_gripper()
        elif isinstance(next_job, list) and isinstance(next_job[0], JointState):
            traj = self.ik_planner.plan_to_joints(next_job)
            if traj is None:
                self._abort("failed to plan to position")
                return

            self.get_logger().info("Planned to position")
            self._execute_joint_trajectory(traj.joint_trajectory)
        else:
            # next_job[0] is None when compute_ik failed. Skipping that waypoint and moving
            # on to the next one could drive the arm into the tower, so stop everything.
            self._abort("IK failed for a waypoint (or bad job in queue)")

        # if isinstance(next_job[0], JointState):

        #     traj = self.ik_planner.plan_to_joints(next_job)
        #     if traj is None:
        #         self.get_logger().error("Failed to plan to position")
        #         return

        #     self.get_logger().info("Planned to position")

        #     self._execute_joint_trajectory(traj.joint_trajectory)
        # elif next_job == 'toggle_grip':
        #     self.get_logger().info("Toggling gripper")
        #     self._toggle_gripper()
        # else:
        #     self.get_logger().error("Unknown job type.")
        #     self.execute_jobs()  # Proceed to next job

    def _switch_to_trajectory_controller(self):
        if not self.switch_cli.wait_for_service(timeout_sec=5.0):
            self.get_logger().warn('No controller_manager, assuming the trajectory controller is already active')
            return
        req = SwitchController.Request()
        req.activate_controllers = ['scaled_joint_trajectory_controller']
        req.deactivate_controllers = ['freedrive_mode_controller', 'forward_position_controller',
                                      'forward_velocity_controller']
        req.strictness = SwitchController.Request.BEST_EFFORT
        req.activate_asap = True
        future = self.switch_cli.call_async(req)
        rclpy.spin_until_future_complete(self, future, timeout_sec=5.0)
        if future.result() is None or not future.result().ok:
            self.get_logger().warn('Could not switch to scaled_joint_trajectory_controller')

    def _toggle_gripper(self):
        if not self.gripper_cli.wait_for_service(timeout_sec=5.0):
            # self.get_logger().error('Gripper service not available')
            # rclpy.shutdown()
            self._abort('gripper service /toggle_gripper not available')
            return

        req = Trigger.Request()
        future = self.gripper_cli.call_async(req)
        # wait for 2 seconds
        rclpy.spin_until_future_complete(self, future, timeout_sec=2.0)

        self.get_logger().info('Gripper toggled.')
        self.execute_jobs()  # Proceed to next job


    def _execute_joint_trajectory(self, joint_traj):
        self.get_logger().info('Waiting for controller action server...')
        self.exec_ac.wait_for_server()

        goal = FollowJointTrajectory.Goal()
        goal.trajectory = joint_traj

        self.get_logger().info('Sending trajectory to controller...')
        send_future = self.exec_ac.send_goal_async(goal)
        send_future.add_done_callback(self._on_goal_sent)

    def _on_goal_sent(self, future):
        goal_handle = future.result()
        if not goal_handle.accepted:
            self._abort('trajectory goal rejected by controller')
            # self.get_logger().error('bonk')
            # rclpy.shutdown()
            return

        self.active_goal_handle = goal_handle

        # Handle case where force threshold was crossed
        # before the goal handle became available
        if self.probe_overforce:
            goal_handle.cancel_goal_async()

        self.get_logger().info('Executing...')
        result_future = goal_handle.get_result_async()
        result_future.add_done_callback(self._on_exec_done)

    # def _on_exec_done(self, future):
    #     try:
    #         result = future.result().result

    #     except Exception as e:
    #         self._abort(f'execution failed: {e}')
    #         return

    #     if result.error_code != FollowJointTrajectory.Result.SUCCESSFUL:
    #         self._abort(
    #             f'controller error {result.error_code}: {result.error_string}'
    #         )
    #         return

    #     self.get_logger().info('Execution complete.')

    #     if self.probe_active:
    #         self._evaluate_probe_step()
    #     else:
    #         self.execute_jobs()

    
    def _on_exec_done(self, future):

        try:
            response = future.result()
            result = response.result
            status = response.status

        except Exception as e:
            self._abort(f'execution failed: {e}')
            return

        self.active_goal_handle = None

        # Case 1: Probe was cancelled due to excessive force
        if self.probe_active and self.probe_overforce:
            self.get_logger().warn("Probe cancelled: excessive force!")

            self.return_home_after_probe(
                False,
                "Probe invalid: excessive force"
            )
            return

        # Case 2: Unexpected trajectory failure
        if status != GoalStatus.STATUS_SUCCEEDED:
            self._abort(f"Trajectory failed. Status: {status}")
            return

        if result.error_code != FollowJointTrajectory.Result.SUCCESSFUL:
            self._abort(
                f'Controller error {result.error_code}: {result.error_string}'
            )
            return

        self.get_logger().info("Execution complete.")

        # Case 3: Probe trajectory completed successfully
        if self.probe_active:

            if self.probe_force_seen:
                self.return_home_after_probe(
                    True,
                    "Good block found!"
                )
            else:
                self.return_home_after_probe(
                    False,
                    "Block invalid: insufficient resistance"
                )

            return

        # Case 4: Return-home trajectory completed
        if self.probe_returning_home:
            self.probe_returning_home = False

            self.get_logger().info("Returned to starting position.")

            self._finish_command(self.probe_result_message)
            return

        # Normal trajectory execution
        self.execute_jobs()


    def _finish_command(self, message="Done"):
        self.job_queue.clear()
        self.command_done = True
        self.status_msg = message

    def _reset_probe_state(self):
        self.probe_active = False
        self.probe_overforce = False
        self.probe_returning_home = False
        self.active_goal_handle = None

    def _abort(self, reason):
        self.get_logger().error(f"Aborting command: {reason}")
        self.job_queue.clear()
        self._reset_probe_state()
        self.command_done = True
        self.status_msg = f"Failed: {reason}"


def main(args=None):
    rclpy.init(args=args)
    node = UR7e_Movement()
    rclpy.spin(node)
    node.destroy_node()

### for just testing the movement portion
# def main(args=None):
#     rclpy.init(args=args)
#     node = UR7e_Movement()

#     # Wait until joint states are received
#     while rclpy.ok() and node.joint_state is None:
#         rclpy.spin_once(node, timeout_sec=0.1)

#     # Create dummy tower pose
#     tower_pose = node.tf_buffer.lookup_transform("base_link", "jenga", Time(), timeout=Duration(seconds=0.5))

#     # Test parameters
#     block_level = 6
#     block_index = 2

#     node.get_logger().info("Testing pull_callback...")

#     node.pull_callback(tower_pose, block_level, block_index)

#     # Keep node alive while asynchronous jobs execute
#     try:
#         rclpy.spin(node)
#     except KeyboardInterrupt:
#         pass
#     finally:
#         node.destroy_node()
#         if rclpy.ok():
#             rclpy.shutdown()


if __name__ == '__main__':
    main()
