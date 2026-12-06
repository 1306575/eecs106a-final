# UR7e Jenga — EECS C106A Fall 2026 Final Project

A UR7e plays Jenga. A wrist-mounted RealSense finds the tower through an ArUco tag. MoveIt plans the arm motions. The robot pokes a chosen block through the tower and pulls it out with the gripper.

Team: Peter Choi, Jaden Nguyen, Jim Phieffer, Lucas Zhou

---

## 1. Repository layout

```
.
├── jenga/                    # top-level bringup: launch file + static TF publisher
│   ├── launch/jenga.launch.py        # RealSense + ArUco + MoveIt/RViz + TF, all in one
│   └── jenga/static_tf_transform.py  # wrist_3_link -> camera_link, ar_marker_1 -> jenga
├── planning/                 # motion server + IK/MoveIt helper + collision scene
│   ├── planning/main.py              # UR7e_Movement node: serves /jenga_command and /jenga_status
│   ├── planning/ik.py                # IKPlanner: wraps /compute_ik and /plan_kinematic_path
│   ├── planning/planning_scene_obstacles.py  # loads config/obstacles.yaml into MoveIt
│   ├── config/obstacles.yaml         # table / wall / computer / camera mount / gripper boxes
│   └── launch/lab5_bringup.launch.py # LEGACY (lab 5), not used
├── control/                  # client: sends goto -> push -> home and waits for each step
│   └── control/main.py
├── command_msgs/             # custom service: srv/Command.srv
├── ros2_aruco/               # ArUco detector node (fork of Nathan Sprague's ros2_aruco)
├── ros2_aruco_interfaces/    # ArucoMarkers.msg
├── reference/                # Aruco_v1.pdf + marker_0001.png (printable tag)
└── frames_2026-11-25_*.pdf   # tf2 view_frames snapshot of a working TF tree
```

`build/`, `install/`, `log/` are colcon outputs and `venv/` is a macOS virtualenv (OpenCV 5, only used to generate marker PNGs on a laptop). None of them belong in git. Add them to `.gitignore`:

```
build/
install/
log/
venv/
.DS_Store
__pycache__/
```

---

## 2. How the nodes talk

```
 control main ──/jenga_command (Command.srv)──▶ planning main ──▶ MoveIt (/compute_ik, /plan_kinematic_path)
      │                                            │         └──▶ /scaled_joint_trajectory_controller
      └──────/jenga_status (std_srvs/Trigger)─────▶│         └──▶ /toggle_gripper (lab gripper service)
                                                   └── TF: base_link -> jenga (from ArUco tag 1)
```

### `/jenga_command` (`command_msgs/srv/Command.srv`)

```
string command      # "goto" | "push" | "pull" | "home" | "probe"
int32 block_level   # 1 = bottom layer, counting up
int32 block_index   # 1..3 across the layer
---
bool done           # true = command ACCEPTED (not finished); false = rejected because busy
```

The call returns right away. To know when the motion has finished, poll `/jenga_status`.

### `/jenga_status` (`std_srvs/srv/Trigger`)

| `success` | `message` | meaning |
|---|---|---|
| `false` | `Executing <cmd>` | still moving; new commands will be rejected |
| `true`  | `Done` | last command finished normally |
| `true`  | `Failed: <reason>` | last command was aborted; the server is free again |

A command is aborted, and the rest of its motion skipped, if any of the following happens: the TF lookup fails (tag not visible), IK fails for any waypoint, planning fails, the controller rejects the trajectory or reports an error, the gripper service is missing, or the command name is unknown. The server keeps running after an abort.

### Commands

| command | what `planning main` does |
|---|---|
| `goto`  | Looks up `base_link -> jenga` and caches it. Moves the wrist above the target block at the current height, then down to the block's height, `PULL_FROM` = 0.11 m in front of the tower (−x). |
| `push`  | From the current wrist pose: pushes +x by `PUSH` = block length + 2 cm at 5 % speed, then backs out to where it started. |
| `pull`  | Uses the cached tower pose from `goto` (looks it up if there is none). Moves above the block, rotates the gripper, descends, closes the gripper, pulls 0.10 m in −x at 1 % speed, lifts, returns to the start pose. |
| `home`  | Returns to the start pose recorded when `planning main` started. |
| `probe` | Not implemented yet. It logs a warning and finishes immediately as `Done`. |

### TF tree

```
world -> base_link -> ... -> wrist_3_link -> camera_link -> camera_color_optical_frame -> ar_marker_1 -> jenga
                                         (jenga tf node)                               (aruco_node)    (jenga tf node)
```

* `wrist_3_link -> camera_link`: hard-coded camera mount transform (`G1` in `static_tf_transform.py`).
* `ar_marker_1 -> jenga`: tower frame = tag 1 shifted +0.15 m along the tag's x axis (`G2`).
* Only **marker ID 1** is supported, and its size is hard-coded to **0.10 m** (`marker_size_map` in `aruco_node.py`). The `marker_size: 0.15` in `aruco_parameters.yaml` is ignored.

---

## 3. Build

ROS 2 Humble (Python 3.10) on the **lab Ubuntu machines**. ROS is not installed on our Macs, so `colcon` only exists in the lab. On a Mac you can only edit code and check syntax:

```bash
python3 -m py_compile control/control/main.py planning/planning/main.py
```

On the lab machine, from the workspace root (the folder that contains `jenga/`, `planning/`, `control/`, ...):

```bash
touch venv/COLCON_IGNORE          # only if venv/ exists: stops colcon from crawling it
colcon build --symlink-install
source install/setup.bash         # in EVERY new terminal
```

Rebuild only what you changed:

```bash
colcon build --packages-select planning control
```

If you change `command_msgs/srv/Command.srv`, rebuild `command_msgs` first, then `planning` and `control`.

---

## 4. Running the full demo

Each block below is its own terminal. Run `source install/setup.bash` in each one first.

### Terminal 1: UR7e driver

Start the robot driver and controllers with the usual lab procedure (same as labs 5–7). The lab setup also has to provide the gripper service `/toggle_gripper`. Neither of these is in this repo.

### Terminal 2: perception + MoveIt + TF

```bash
ros2 launch jenga jenga.launch.py
# without RViz:
ros2 launch jenga jenga.launch.py launch_rviz:=false
```

This starts:
* the RealSense (`realsense2_camera/rs_launch.py`, 1920x1080 color, pointcloud on)
* the `ros2_aruco` detector → `/aruco_markers`, `/aruco_poses`, TF `ar_marker_1`
* MoveIt (`ur_moveit_config/ur_moveit.launch.py`, `ur_type:=ur7e`) with RViz
* `jenga tf` static transforms (camera mount + `jenga` frame)

If any of these processes exits, the whole launch shuts down.

### Terminal 3: collision objects for MoveIt

```bash
ros2 run planning planning_scene_obstacles
# or with a different yaml:
ros2 run planning planning_scene_obstacles --ros-args -p obstacles_config:=/abs/path/obstacles.yaml
```

This adds the table, wall, computer, camera mount and gripper boxes from `planning/config/obstacles.yaml`. `jenga.launch.py` does **not** start it, so run it yourself, or IK/planning will ignore those obstacles.

### Terminal 4: motion server

**Before starting:** freedrive the arm to the observation pose, where the camera can see tag 1. The node records the first `/joint_states` it receives as the start pose. Both `home` and the end of `pull` return to it.

```bash
ros2 run planning main
```

It switches to `scaled_joint_trajectory_controller`, then serves `/jenga_command` and `/jenga_status`. It stays up between commands, so you only start it once.

### Terminal 5: send commands

**Option A: scripted sequence.** Runs goto → push → home on level 3, index 3. It waits for each step to finish and stops at the first failure.

```bash
ros2 run control main
```

To change the block or the sequence, edit the loop in `main()` of `control/control/main.py`:

```python
for cmd in ["goto", "push", "home"]:
    if not node.send_command_and_wait(cmd, 3, 3):   # (command, block_level, block_index)
```

Then rebuild `control`.

**Option B: one command at a time from the CLI.** Wait for each command to finish before you send the next one, or it will be rejected.

```bash
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'goto', block_level: 3, block_index: 2}"
ros2 service call /jenga_status std_srvs/srv/Trigger          # repeat until success: true
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'push', block_level: 3, block_index: 2}"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'home', block_level: 0, block_index: 0}"
```

`push`, `home` and `probe` ignore `block_level` and `block_index`, but the fields still have to be filled in.

---

## 5. Standalone / debugging commands

| Command | What it does |
|---|---|
| `ros2 service call /jenga_status std_srvs/srv/Trigger` | Is the motion server busy, done, or failed (and why)? |
| `ros2 service list \| grep -E "jenga_command\|jenga_status\|toggle_gripper\|compute_ik"` | Check that all required services are up |
| `ros2 run jenga tf` | Only the static TFs (camera mount + `jenga` frame) |
| `ros2 launch ros2_aruco aruco_recognition.launch.py` | Only the ArUco detector (needs the RealSense running) |
| `ros2 launch realsense2_camera rs_launch.py rgb_camera.color_profile:=1920x1080x30` | Only the camera |
| `ros2 topic echo /aruco_markers` | Check that tag 1 is detected |
| `ros2 run tf2_ros tf2_echo base_link jenga` | Where the robot thinks the tower is (the same lookup `goto` uses) |
| `ros2 run tf2_tools view_frames` | Dump the TF tree to a PDF (compare with `frames_2026-11-25_*.pdf`) |
| `ros2 run planning ik` | IK self-test from a fixed joint state (needs MoveIt running) |
| `ros2 run ros2_aruco aruco_generate_marker --id 1 --size 500 --dictionary DICT_5X5_250` | Writes `marker_0001.png`. Print it so the black square is **10 cm** wide. |

**Smoke test after any change to `planning/main.py`:** send `probe` and then a misspelled command (e.g. `gotoo`). `/jenga_status` should show `Done` for the first and `Failed: unknown command 'gotoo'` for the second, and the next real command should still be accepted.

---

## 6. Tunable constants (`planning/planning/main.py`)

| Name | Value | Meaning |
|---|---|---|
| `GRIPPER_LENGTH` | 0.14 m | wrist_3_link → fingertip offset |
| `PRE_GRASP_CLEARANCE` | 0.10 m | hover height above the block before grasping |
| `BLOCK_HEIGHT / WIDTH / LENGTH` | 0.025 / 0.04 / 0.119 m | Jenga block size |
| `PULL_FROM` | 0.11 m | standoff from the tower origin in −x |
| `PULL_AMT` | 0.10 m | how far `pull` drags the block |
| `PUSH` | LENGTH + 0.02 | how far `push` pokes |

Block target (in `base_link`, with tower origin `(x, y, z)`):

```
block_x = x − PULL_FROM
block_y = y − 1.5·W + (index − 0.5)·W     # index 1,2,3 → y−W, y, y+W
block_z = z + (level − 0.5)·H
```

The tower is assumed to be axis-aligned with `base_link` (`tower_rot` is read but not used). The same constants are copied into `control/control/main.py`, but they are unused there.

---

## 7. Known issues / TODO

1. **`probe` is a stub.** Torque-based block scoring (the force-probing step in the proposal) and the game-logic node are not implemented yet.
2. **`pull` grabs from the same side `push` starts from.** Both use `x − PULL_FROM`. If the plan is to push the block out the far side and then grab it there, `pull` needs the opposite x side and pull direction.
3. **The tower pose is cached.** `goto` refreshes it, but a `pull` sent without a `goto` first reuses whatever pose was cached last. If you move the tower, run `goto` again (or restart `planning main`).
4. **Dangling entry points.** `planning/setup.py` lists `tf`, `transform_cube_pose` and `gripper`, and `jenga/setup.py` lists `JointTrajectory` and `main`. None of these modules exist, so `ros2 run` on them fails with an import error. `planning/launch/lab5_bringup.launch.py` depends on a `perception` package that is not in this repo.
5. **The ArUco node crashes on any tag other than ID 1.** `marker_size_map[marker_id]` raises `KeyError`, and because of the launch file's shutdown-on-exit, everything in Terminal 2 goes down with it. Keep other tags out of view, or add them to the map.
6. `aruco_node.py` uses the pre-4.7 OpenCV API (`Dictionary_get`, `DetectorParameters_create`). It works with the lab machines' system OpenCV, not with the OpenCV 5 in `venv/`.
7. If `/jenga_command` is called while the server is busy, the request is rejected (`done: false`) and not queued.
