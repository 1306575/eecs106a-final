
import rclpy
from rclpy.node import Node

from moveit_msgs.srv import GetPositionIK, GetMotionPlan, GetCartesianPath
from moveit_msgs.msg import (
    Constraints,
    JointConstraint,
    RobotState,
)
from geometry_msgs.msg import PoseStamped
from sensor_msgs.msg import JointState
from builtin_interfaces.msg import Duration

from moveit_msgs.srv import GetPositionFK

import sys


class IKPlanner(Node):
    def __init__(self):
        super().__init__('ik_planner')

        # ---- Clients ----
        self.ik_client = self.create_client(
            GetPositionIK, '/compute_ik'
        )

        self.fk_client = self.create_client(
            GetPositionFK, '/compute_fk'
        )

        while not self.fk_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('Waiting for /compute_fk service...')

        self.plan_client = self.create_client(
            GetMotionPlan, '/plan_kinematic_path'
        )

        self.cartesian_client = self.create_client(
            GetCartesianPath, '/compute_cartesian_path'
        )

        for srv, name in [
            (self.ik_client, 'compute_ik'),
            (self.plan_client, 'plan_kinematic_path'),
            (self.cartesian_client, 'compute_cartesian_path')
        ]:
            while not srv.wait_for_service(timeout_sec=1.0):
                self.get_logger().info(
                    f'Waiting for /{name} service...'
                )

        # Maps returned IK JointState objects to their Cartesian targets.
        # This lets plan_to_joints preserve its existing interface.
        self.cartesian_targets = {}

        # Cartesian interpolation resolution (meters).
        self.cartesian_step = 0.005

    def compute_fk(self, joint_state):

        req = GetPositionFK.Request()

        req.header.frame_id = 'base_link'
        req.header.stamp = self.get_clock().now().to_msg()

        req.fk_link_names = ['wrist_3_link']

        req.robot_state.joint_state = joint_state
        req.robot_state.is_diff = False

        future = self.fk_client.call_async(req)
        rclpy.spin_until_future_complete(self, future)

        if future.result() is None:
            self.get_logger().error('FK service failed.')
            return None

        result = future.result()

        if result.error_code.val != result.error_code.SUCCESS:
            self.get_logger().error(
                f'FK failed: {result.error_code.val}'
            )
            return None

        return result.pose_stamped[0].pose

    # -----------------------------------------------------------
    # Compute IK for a Cartesian target
    # -----------------------------------------------------------
    def compute_ik(
        self,
        current_joint_state,
        x, y, z,
        qx=0.0, qy=1.0, qz=0.0, qw=0.0
    ):

        pose = PoseStamped()
        pose.header.frame_id = 'base_link'
        pose.header.stamp = self.get_clock().now().to_msg()

        pose.pose.position.x = x
        pose.pose.position.y = y
        pose.pose.position.z = z

        pose.pose.orientation.x = qx
        pose.pose.orientation.y = qy
        pose.pose.orientation.z = qz
        pose.pose.orientation.w = qw

        ik_req = GetPositionIK.Request()

        ik_req.ik_request.avoid_collisions = True
        ik_req.ik_request.timeout = Duration(sec=5)
        ik_req.ik_request.group_name = 'ur_manipulator'

        ik_req.ik_request.robot_state.joint_state = current_joint_state
        ik_req.ik_request.robot_state.is_diff = False

        ik_req.ik_request.ik_link_name = 'wrist_3_link'
        ik_req.ik_request.pose_stamped = pose

        future = self.ik_client.call_async(ik_req)
        rclpy.spin_until_future_complete(self, future)

        if future.result() is None:
            self.get_logger().error('IK service failed.')
            return None

        result = future.result()

        if result.error_code.val != result.error_code.SUCCESS:
            self.get_logger().error(
                f'IK failed, code: {result.error_code.val}'
            )
            return None

        self.get_logger().info('IK solution found.')

        solution = result.solution.joint_state

        # Remember the Cartesian target associated with this solution.
        self.cartesian_targets[id(solution)] = pose.pose

        return solution

    # -----------------------------------------------------------
    # Plan a straight-line Cartesian trajectory
    # -----------------------------------------------------------
    
    def plan_cartesian(self, target_pose, vel_scale, acc_scale):

        req = GetCartesianPath.Request()

        req.header.frame_id = 'base_link'
        req.header.stamp = self.get_clock().now().to_msg()

        # Use the current robot state
        req.start_state = RobotState()
        req.start_state.is_diff = True

        req.group_name = 'ur_manipulator'
        req.link_name = 'wrist_3_link'

        req.waypoints = [target_pose]

        # Cartesian interpolation resolution: 5 mm
        req.max_step = self.cartesian_step

        # Disable relative joint jump checking
        req.jump_threshold = 0.0

        # Disable absolute joint jump checking
        req.prismatic_jump_threshold = 0.0
        req.revolute_jump_threshold = 0.0

        req.avoid_collisions = True

        # # Limit Cartesian speed directly instead of scaling joint velocity.
        # req.cartesian_speed_limited_link = 'wrist_3_link'
        # req.max_cartesian_speed = 0.1 * vel_scale

        future = self.cartesian_client.call_async(req)
        rclpy.spin_until_future_complete(self, future)

        if future.result() is None:
            self.get_logger().error('Cartesian path service failed.')
            return None

        result = future.result()

        if result.error_code.val != result.error_code.SUCCESS:
            self.get_logger().error(
                f'Cartesian planning failed: {result.error_code.val}'
            )
            return None

        self.get_logger().info(
            f'Cartesian path computed: {result.fraction * 100:.1f}% complete'
        )

        if result.fraction < 0.99:
            self.get_logger().error(
                'Cartesian path incomplete. Aborting.'
            )
            return None

        trajectory = result.solution

        trajectory = self.scale_trajectory_speed(
            trajectory,
            vel_scale,
            acc_scale
        )

        return trajectory

    def scale_trajectory_speed(self, trajectory, vel_scale, acc_scale):
        """
        Scale the timing of a trajectory while preserving its path.

        vel_scale: velocity scaling factor (0, 1]
        acc_scale: acceleration scaling factor (0, 1]
        """

        if not (0.0 < vel_scale <= 1.0):
            raise ValueError("vel_scale must be between 0 and 1")

        if not (0.0 < acc_scale <= 1.0):
            raise ValueError("acc_scale must be between 0 and 1")

        # Determine the required time scaling factor
        time_scale = max(
            1.0 / vel_scale,
            1.0 / (acc_scale ** 0.5)
        )

        for point in trajectory.joint_trajectory.points:

            # Scale time_from_start
            total_time = (
                point.time_from_start.sec
                + point.time_from_start.nanosec * 1e-9
            )

            scaled_time = total_time * time_scale

            point.time_from_start.sec = int(scaled_time)
            point.time_from_start.nanosec = int(
                (scaled_time % 1.0) * 1e9
            )

            # Scale velocities
            point.velocities = [
                velocity / time_scale
                for velocity in point.velocities
            ]

            # Scale accelerations
            point.accelerations = [
                acceleration / (time_scale ** 2)
                for acceleration in point.accelerations
            ]

        return trajectory


    # -----------------------------------------------------------
    # Plan motion given a desired joint configuration
    #
    # Existing interface is preserved:
    # plan_to_joints([joint_state, vel_scale, acc_scale])
    # -----------------------------------------------------------
    def plan_to_joints(self, job):

        target_joint_state = job[0]
        vel_scale = job[1]
        acc_scale = job[2]

        # Check whether this JointState originated from compute_ik().
        target_pose = self.cartesian_targets.pop(
            id(target_joint_state), None
        )

        if target_pose is None:
            self.get_logger().info(
                'No cached Cartesian target. Computing FK...'
            )

            target_pose = self.compute_fk(target_joint_state)

            if target_pose is None:
                return None

        self.get_logger().info(
            'Planning Cartesian straight-line trajectory...'
        )

        return self.plan_cartesian(
            target_pose,
            vel_scale,
            acc_scale
        )


def main(args=None):
    rclpy.init(args=args)
    node = IKPlanner()

    current_state = JointState()
    current_state.name = [
        'shoulder_pan_joint',
        'shoulder_lift_joint',
        'elbow_joint',
        'wrist_1_joint',
        'wrist_2_joint',
        'wrist_3_joint'
    ]

    current_state.position = [
        4.722, -1.850, -1.425,
        -1.405, 1.593, -3.141
    ]

    node.get_logger().info('Testing IK computation...')

    ik_result = node.compute_ik(
        current_state, 0.125, 0.611, 0.423
    )

    if ik_result is None:
        node.get_logger().error('IK computation returned None.')
        sys.exit(1)

    trajectory = node.plan_to_joints([ik_result, 0.2, 0.2])

    if trajectory is not None:
        node.get_logger().info(
            'Cartesian trajectory successfully computed.'
        )

    node.destroy_node()
    rclpy.shutdown()


if __name__ == '__main__':
    main()


# import rclpy
# from rclpy.node import Node
# from moveit_msgs.srv import GetPositionIK, GetMotionPlan
# from moveit_msgs.msg import PositionIKRequest, Constraints, JointConstraint
# from geometry_msgs.msg import PoseStamped
# from sensor_msgs.msg import JointState
# from builtin_interfaces.msg import Duration
# import sys


# # Example usage:
# # -------------------------------------------------
# # current joint state (replace with your robot's)
# # current_state = JointState()
# # current_state.name = [
# #     'shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
# #     'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint'
# # ]
# # current_state.position = [0.0, -1.57, 1.57, 0.0, 0.0, 0.0]

# # Compute IK for target point
# # ik_solution = node.compute_ik(current_state, 0.4, 0.1, 0.3)

# # if ik_solution:
# #     # Plan motion to the found joint configuration
# #     trajectory = node.plan_to_joints(ik_solution)
# #     if trajectory:
# #         node.get_logger().info('Trajectory ready to execute.')


# class IKPlanner(Node):
#     def __init__(self):
#         super().__init__('ik_planner')

#         # ---- Clients ----
#         self.ik_client = self.create_client(GetPositionIK, '/compute_ik')
#         self.plan_client = self.create_client(GetMotionPlan, '/plan_kinematic_path')

#         for srv, name in [(self.ik_client, 'compute_ik'),
#                           (self.plan_client, 'plan_kinematic_path')]:
#             while not srv.wait_for_service(timeout_sec=1.0):
#                 self.get_logger().info(f'Waiting for /{name} service...')

#     # -----------------------------------------------------------
#     # TODO: Compute IK for a given (x, y, z) + quat and current robot joint state
#     # -----------------------------------------------------------
#     def compute_ik(self, current_joint_state, x, y, z,
#                    qx=0.0, qy=1.0, qz=0.0, qw=0.0): # Think about why the default quaternion is like this. Why is qy=1?
#         pose = PoseStamped()
#         pose.header.frame_id = 'base_link'
        
#         pose.header.stamp = self.get_clock().now().to_msg()
#         pose.pose.position.x = x # TODO: There are multiple parts/lines to fill here!
#         pose.pose.position.y = y
#         pose.pose.position.z = z
#         pose.pose.orientation.x = qx
#         pose.pose.orientation.y = qy
#         pose.pose.orientation.z = qz
#         pose.pose.orientation.w = qw


#         ik_req = GetPositionIK.Request()
#         # TODO: Lookup the format for ik request and build ik_req by filling in necessary parameters. What is your end-effector link name?
#         ik_req.ik_request.avoid_collisions = True
#         ik_req.ik_request.timeout = Duration(sec=5)
#         ik_req.ik_request.group_name = 'ur_manipulator'

#         ik_req.ik_request.robot_state.joint_state = current_joint_state
#         ik_req.ik_request.robot_state.is_diff = False
        
#         ik_req.ik_request.ik_link_name = "wrist_3_link"

#         ik_req.ik_request.pose_stamped = pose

        

#         future = self.ik_client.call_async(ik_req)
#         rclpy.spin_until_future_complete(self, future)

#         if future.result() is None:
#             self.get_logger().error('IK service failed.')
#             return None

#         result = future.result()
#         if result.error_code.val != result.error_code.SUCCESS:
#             self.get_logger().error(f'IK failed, code: {result.error_code.val}')
#             return None

#         self.get_logger().info('IK solution found.')
#         return result.solution.joint_state

#     # -----------------------------------------------------------
#     # Plan motion given a desired joint configuration
#     # -----------------------------------------------------------
#     def plan_to_joints(self, job):
#         target_joint_state = job[0]
#         vel_scale = job[1]
#         acc_scale = job[2]
        
#         req = GetMotionPlan.Request()
#         req.motion_plan_request.group_name = 'ur_manipulator'
#         req.motion_plan_request.allowed_planning_time = 5.0
#         req.motion_plan_request.planner_id = "RRTConnectkConfigDefault"

#         goal_constraints = Constraints()
#         for name, pos in zip(target_joint_state.name, target_joint_state.position):
#             goal_constraints.joint_constraints.append(
#                 JointConstraint(
#                     joint_name=name,
#                     position=pos,
#                     tolerance_above=0.01,
#                     tolerance_below=0.01,
#                     weight=1.0
#                 )
#             )

#         if vel_scale != 1.0:
#             req.motion_plan_request.max_velocity_scaling_factor = vel_scale

#         if acc_scale != 1.0:
#             req.motion_plan_request.max_acceleration_scaling_factor = acc_scale

#         req.motion_plan_request.goal_constraints.append(goal_constraints)
#         future = self.plan_client.call_async(req)
#         rclpy.spin_until_future_complete(self, future)

#         if future.result() is None:
#             self.get_logger().error('Planning service failed.')
#             return None

#         result = future.result()
#         if result.motion_plan_response.error_code.val != 1:
#             self.get_logger().error('Planning failed.')
#             return None

#         self.get_logger().info('Motion plan computed successfully.')
#         return result.motion_plan_response.trajectory


# def main(args=None):
#     rclpy.init(args=args)
#     node = IKPlanner()

#     # ---------- Test setup ----------
#     current_state = JointState()
#     current_state.name = [
#         'shoulder_pan_joint', 'shoulder_lift_joint', 'elbow_joint',
#         'wrist_1_joint', 'wrist_2_joint', 'wrist_3_joint'
#     ]

#     current_state.position = [4.722, -1.850, -1.425, -1.405, 1.593, -3.141]

#     # ---------- Run IK ----------
#     node.get_logger().info("Testing IK computation...")
#     ik_result = node.compute_ik(current_state, 0.125, 0.611, 0.423)

#     # ---------- Check correctness ----------
#     if ik_result is None:
#         node.get_logger().error("IK computation returned None.")
#         sys.exit(1)

#     if not hasattr(ik_result, "name") or not hasattr(ik_result, "position"):
#         node.get_logger().error("IK result missing required fields (name, position).")
#         sys.exit(1)

#     if len(ik_result.name) != len(ik_result.position):
#         node.get_logger().error("IK joint names and positions length mismatch.")
#         sys.exit(1)

#     if len(ik_result.name) < 6:
#         node.get_logger().error("IK returned fewer than 6 joints — likely incorrect.")
#         sys.exit(1)

#     node.get_logger().info("IK check passed.")
    
#     rclpy.spin(node)
#     node.destroy_node()
#     rclpy.shutdown()


# if __name__ == '__main__':
#     main()