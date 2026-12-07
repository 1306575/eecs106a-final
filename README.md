# UR7e Jenga — EECS C106A Fall 2026 Final Project

A UR7e plays Jenga. A wrist-mounted RealSense finds the tower through an ArUco tag. MoveIt plans the arm motions. A force sensor on the pusher tells the robot whether a block is loose enough. The robot then pushes the block through the tower, and can pull it out with the gripper.

Team: Peter Choi, Jaden Nguyen, Jim Phieffer, Lucas Zhou

---

## 0. Quick Start

Everything runs on the **lab Ubuntu machine** (ROS 2 Humble). Open the terminals in order, and run the two `source` lines in **every** terminal before anything else.

```bash
cd <workspace root>            # the folder that contains jenga/, planning/, control/, force/ ...
source install/setup.bash
```

**One-time setup** (first time on a machine, or after pulling changes to `setup.py`, `.srv`, launch or config files):

```bash
pip3 install websockets pyserial             # needed by the force node
touch venv/COLCON_IGNORE                     # only if venv/ exists
colcon build --symlink-install               # after this, edits to .py files need no rebuild
source install/setup.bash
```

**Terminal 1: robot driver.** Bring up the UR7e driver and the `/toggle_gripper` service with the usual lab procedure.

**Terminal 2: camera, ArUco, MoveIt + RViz, static TF**

```bash
ros2 launch jenga jenga.launch.py
```

**Terminal 3: collision objects**

```bash
ros2 run planning planning_scene_obstacles
```

**Terminal 4: force sensor → `/force`**

```bash
ros2 run force force
```

**Terminal 5: motion server.** First freedrive the arm to the observation pose, where the camera can see tag 1. Then:

```bash
ros2 run planning main
# with tuned values:
ros2 run planning main --ros-args -p gripper_length:=0.165 -p push_distance:=0.144 -p force_threshold:=200000 -p no_force_threshold:=115000
```

**Terminal 6: run a sequence**

```bash
ros2 run control main                                                          # default: goto → probe → push, level 6, index 2
ros2 run control main --ros-args -p level:=4 -p index:=3                       # another block
ros2 run control main --ros-args -p commands:="[goto, probe]" -p level:=4 -p index:=3
ros2 run control main --ros-args -p commands:="[home]"                         # back to the observation pose
ros2 run control main --ros-args -p commands:="[calib]"                        # check the tag / TF calibration
```

The sequence stops at the first step that fails. It also stops right after `probe` if the probe rejects the block, so `push` only runs on a good block.

**Quick checks if something does not move**

```bash
ros2 service call /jenga_status std_srvs/srv/Trigger     # busy / done / failed + reason
ros2 topic echo /force                                   # force readings arriving?
ros2 run tf2_ros tf2_echo base_link jenga                # can the robot see the tower?
```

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
├── control/                  # client: runs a command sequence and waits for each step
│   └── control/main.py
├── force/                    # force sensor bridge: WebSocket -> /force (std_msgs/Int32)
│   ├── force/force.py                # ROS node
│   └── force/client.py               # plain debug script, prints the raw stream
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
 force sensor ──WebSocket──▶ force ──/force (Int32)──▶ planning main
                                                         ▲   │──▶ MoveIt (/compute_ik, /plan_kinematic_path)
 control main ──/jenga_command (Command.srv)─────────────┤   │──▶ /scaled_joint_trajectory_controller
      └──────── /jenga_status (std_srvs/Trigger) ────────┘   │──▶ /toggle_gripper (lab gripper service)
                                                             └── TF: base_link -> jenga (from ArUco tag 1)
```

### `/jenga_command` (`command_msgs/srv/Command.srv`)

```
string command      # "goto" | "probe" | "push" | "pull" | "home" | "calib"
int32 block_level   # 1 = bottom layer, counting up
int32 block_index   # 1..3 across the layer
---
bool done           # true = command ACCEPTED (not finished); false = rejected because busy
bool valid_block    # currently never set by planning; read the probe result from /jenga_status
```

The call returns right away. To know when the motion has finished, and how it ended, poll `/jenga_status`.

### `/jenga_status` (`std_srvs/srv/Trigger`)

| `success` | `message` | meaning |
|---|---|---|
| `false` | `Executing <cmd>` | still moving; new commands will be rejected |
| `true`  | `Done` | last command (not a probe) finished normally |
| `true`  | `Good block found!` | probe finished: block is loose, OK to push |
| `true`  | `Probe invalid: excessive force` | probe stopped early: block is too tight |
| `true`  | `Block invalid: insufficient resistance` | probe finished but never touched anything firm (missed the block?) |
| `true`  | `Failed: <reason>` | last command was aborted; the server is free again |

A command is aborted, and the rest of its motion skipped, if any of the following happens: the TF lookup fails (tag not visible), IK fails for any waypoint, planning fails, the controller rejects the trajectory or reports an error, the gripper service is missing, or the command name is unknown. The server keeps running after an abort, and the probe state is reset.

`control` treats a probe that ends with anything other than `Good block found!` as "stop here". That string is `GOOD_BLOCK_MSG` in `control/control/main.py`, and it must match the text in `planning/planning/main.py`.

### Commands

| command | what `planning main` does |
|---|---|
| `goto`  | Looks up `base_link -> jenga` and caches it. Moves the wrist above the target block at the current height, then down to the block's height. The pusher tip ends up 2 cm in front of the block's face (see section 6). |
| `probe` | Records the current joint angles. Plans one continuous 20 mm move in +x at 1 % speed. While it moves, a reading above `no_force_threshold` marks "contact", and a reading above `force_threshold` cancels the motion at once. Afterwards it always returns to the recorded joint angles and reports the result (table above). |
| `push`  | From the current wrist pose: pushes +x by `push_distance` at 5 % speed, then backs out to where it started. |
| `pull`  | Uses the cached tower pose from `goto` (looks it up if there is none). Moves above the block, rotates the gripper, descends, closes the gripper, pulls 0.10 m in −x at 1 % speed, lifts, returns to the start pose. |
| `home`  | Returns to the start pose recorded when `planning main` started. |
| `calib` | Moves the wrist straight above ArUco tag 1, so the fingertips are 5 cm above the tag. If they are not centered over the tag, the camera mount transform `G1` needs fixing. |

`probe`, `push`, `home` and `calib` ignore `block_level` and `block_index`.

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
python3 -m py_compile control/control/main.py planning/planning/main.py force/force/force.py
```

On the lab machine, from the workspace root:

```bash
pip3 install websockets pyserial  # force node dependencies (pyserial is imported but not used yet)
touch venv/COLCON_IGNORE          # only if venv/ exists: stops colcon from crawling it
colcon build --symlink-install
source install/setup.bash         # in EVERY new terminal
```

With `--symlink-install`, the installed Python files are links back to the source. Editing a `.py` file takes effect the next time you `ros2 run` it, with no rebuild. You still need to rebuild after changing a `setup.py`, a `.srv`, a launch file or a config file.

If the workspace was first built **without** `--symlink-install`, wipe it once and rebuild:

```bash
rm -rf build install
colcon build --symlink-install
source install/setup.bash
```

Rebuild only some packages:

```bash
colcon build --symlink-install --packages-select command_msgs force planning control
```

If you change `command_msgs/srv/Command.srv`, rebuild `command_msgs` together with `planning` and `control`. Otherwise they fail at run time with a service type mismatch.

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

### Terminal 4: force sensor

```bash
ros2 run force force
```

The node connects to the sensor's WebSocket and publishes every reading as an integer on `/force`. It reconnects automatically if the connection drops. The URL is hard-coded as `URL` at the top of `force/force/force.py`. It is a temporary `trycloudflare.com` tunnel, so **its address changes every time the tunnel is restarted**: update `URL` (in `force.py` and `client.py`) whenever that happens.

Without this node, `probe` never sees any force and always reports `Block invalid: insufficient resistance`.

### Terminal 5: motion server

**Before starting:** freedrive the arm to the observation pose, where the camera can see tag 1. The node records the first `/joint_states` it receives as the start pose. Both `home` and the end of `pull` return to it.

```bash
ros2 run planning main
```

It switches to `scaled_joint_trajectory_controller`, prints the parameter values it is using, then serves `/jenga_command` and `/jenga_status`. It stays up between commands, so you only start it once.

Parameters (read once at startup, so restart the node to change them):

| parameter | default | type | meaning |
|---|---|---|---|
| `gripper_length` | 0.165 | float (m) | wrist_3_link → fingertip offset |
| `push_distance` | 0.144 | float (m) | how far `push` pokes (block length + 2.5 cm) |
| `force_threshold` | 200000 | int | above this, `probe` cancels: block too tight |
| `no_force_threshold` | 115000 | int | above this, `probe` counts as "touched the block" |

```bash
ros2 run planning main --ros-args -p gripper_length:=0.17 -p push_distance:=0.15
ros2 run planning main --ros-args -p force_threshold:=180000 -p no_force_threshold:=120000
```

Lengths must be written as decimals (`0.0`, not `0`), and thresholds as integers (`180000`, not `180000.0`). Otherwise the node fails at startup with a parameter type error. Restarting the node also re-records the start pose, so freedrive back to the observation pose first.

### Terminal 6: send commands

**Option A: `control main`.** Runs a list of commands on one block. It waits for each step to finish and stops at the first failure, or after a probe that rejects the block.

| parameter | default | type |
|---|---|---|
| `commands` | `[goto, probe, push]` | list of strings |
| `level` | 6 | int |
| `index` | 2 | int |

```bash
ros2 run control main
ros2 run control main --ros-args -p level:=4 -p index:=3
ros2 run control main --ros-args -p commands:="[goto, probe]" -p level:=4 -p index:=3
ros2 run control main --ros-args -p commands:="[home]"
```

`commands` must keep its square brackets, even for a single command. `-p commands:=home` is a string, not a list, and is rejected.

When a probe rejects the block, the arm stays at the probe start pose with the pusher already backed out. Run `-p commands:="[home]"` to go back to the observation pose, or `goto` another block.

**Option B: one command at a time from the CLI.** Wait until `/jenga_status` says `success: true` before you send the next command, or it will be rejected.

```bash
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'goto', block_level: 6, block_index: 2}"
ros2 service call /jenga_status std_srvs/srv/Trigger          # repeat until success: true
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'probe', block_level: 6, block_index: 2}"
ros2 service call /jenga_status std_srvs/srv/Trigger          # read the probe result in "message"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'push', block_level: 6, block_index: 2}"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'home', block_level: 0, block_index: 0}"
```

---

## 5. Standalone / debugging commands

| Command | What it does |
|---|---|
| `ros2 service call /jenga_status std_srvs/srv/Trigger` | Is the motion server busy, done, or failed (and why)? Also shows the last probe result |
| `ros2 service list \| grep -E "jenga_command\|jenga_status\|toggle_gripper\|compute_ik"` | Check that all required services are up |
| `ros2 topic echo /force` | Live force readings (needs `ros2 run force force`) |
| `ros2 topic hz /force` | How fast force readings arrive |
| `python3 force/force/client.py` | Print the raw sensor stream without ROS (needs `websockets`) |
| `ros2 run control main --ros-args -p commands:="[calib]"` | Fingertips go 5 cm above tag 1: a visual check of the camera calibration |
| `ros2 param list /cube_grasp` | Parameters of the running motion server |
| `ros2 param get /cube_grasp force_threshold` | Value it is actually using |
| `ros2 run jenga tf` | Only the static TFs (camera mount + `jenga` frame) |
| `ros2 launch ros2_aruco aruco_recognition.launch.py` | Only the ArUco detector (needs the RealSense running) |
| `ros2 launch realsense2_camera rs_launch.py rgb_camera.color_profile:=1920x1080x30` | Only the camera |
| `ros2 topic echo /aruco_markers` | Check that tag 1 is detected |
| `ros2 run tf2_ros tf2_echo base_link jenga` | Where the robot thinks the tower is (the same lookup `goto` uses) |
| `ros2 run tf2_tools view_frames` | Dump the TF tree to a PDF (compare with `frames_2026-11-25_*.pdf`) |
| `ros2 run planning ik` | IK self-test from a fixed joint state (needs MoveIt running) |
| `ros2 run ros2_aruco aruco_generate_marker --id 1 --size 500 --dictionary DICT_5X5_250` | Writes `marker_0001.png`. Print it so the black square is **10 cm** wide. |

**Smoke test after any change to `planning/main.py`:** send a misspelled command (e.g. `-p commands:="[gotoo]"`). `/jenga_status` should show `Failed: unknown command 'gotoo'`, and the next real command should still be accepted.

**Probe test:** run `[goto, probe]` on a block you know is tight. You should see `Probe invalid: excessive force`, with the pusher backing out to where it started.

---

## 6. Constants and geometry (`planning/planning/main.py`)

The four values in the parameter table above are defined here as constants, and the constants are used as the parameter defaults. The rest can only be changed in code:

| Name | Value | Meaning |
|---|---|---|
| `PUSHER_LENGTH` | 0.16375 m | wrist_3_link → pusher tip, along x |
| `Y_OFFSET` | 0.0 m | sideways correction added to every block's y |
| `PRE_GRASP_CLEARANCE` | 0.10 m | hover height above the block before grasping (`pull`) |
| `BLOCK_HEIGHT / WIDTH / LENGTH` | 0.025 / 0.04 / 0.119 m | Jenga block size |
| `PULL_FROM` | 0.11 m | standoff from the tower origin in −x, used by `pull` |
| `PULL_AMT` | 0.10 m | how far `pull` drags the block |

Block target used by `goto` (in `base_link`, with tower origin `(x, y, z)`):

```
block_x = x − PUSHER_LENGTH − LENGTH/2 − 0.02    # pusher tip 2 cm in front of the block face
block_y = y − 1.5·W + (index − 0.5)·W + Y_OFFSET  # index 1,2,3 → y−W, y, y+W
block_z = z + (level − 0.5)·H
```

`pull` still uses `block_x = x − PULL_FROM`. The tower is assumed to be axis-aligned with `base_link` (`tower_rot` is read but not used).

---

## 7. Known issues / TODO

1. **The force node blocks its own executor.** `read_serial` is a timer callback that never returns (it loops on the WebSocket forever). Publishing works, but the node handles nothing else, and Ctrl-C may need a second press.
2. **The force sensor URL is hard-coded** in two files, and it changes whenever the Cloudflare tunnel restarts. It should become a ROS parameter.
3. **One spike counts as contact.** `probe` reports a good block if *any* single reading crosses `no_force_threshold`, so noise can pass a block. A block so loose that it never reaches `no_force_threshold` is rejected as "insufficient resistance".
4. **Backing out after a probe uses RRTConnect in joint space.** With the pusher still inside the tower, the path back is not guaranteed to be a straight line in −x.
5. **`valid_block` in `Command.srv` and the `/probe_force` publisher are unused.** The probe result only comes back through the `/jenga_status` message.
6. **`run_autonomous()` in `control/main.py` does not work** (it calls `get_status()`, which does not exist, and reads fields that Trigger does not have). `main()` does not call it.
7. **`pull` grabs from the same side `push` starts from.** If the plan is to push the block out the far side and grab it there, `pull` needs the opposite x side and pull direction.
8. **The tower pose is cached.** `goto` refreshes it, but a `pull` sent without a `goto` first reuses whatever pose was cached last. If you move the tower, run `goto` again.
9. **Dangling entry points.** `planning/setup.py` lists `tf`, `transform_cube_pose` and `gripper`, and `jenga/setup.py` lists `JointTrajectory` and `main`. None of these modules exist. `planning/launch/lab5_bringup.launch.py` depends on a `perception` package that is not in this repo.
10. **The ArUco node crashes on any tag other than ID 1.** `marker_size_map[marker_id]` raises `KeyError`, and because of the launch file's shutdown-on-exit, everything in Terminal 2 goes down with it.
11. `aruco_node.py` uses the pre-4.7 OpenCV API (`Dictionary_get`, `DetectorParameters_create`). It works with the lab machines' system OpenCV, not with the OpenCV 5 in `venv/`.
12. If `/jenga_command` is called while the server is busy, the request is rejected (`done: false`), not queued.
