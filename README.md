# UR7e Jenga — EECS C106A Fall 2026 Final Project

A UR7e plays Jenga. A wrist-mounted RealSense finds the tower through an ArUco tag. MoveIt plans straight-line (Cartesian) arm motions. A force sensor on the pusher tells the robot whether a block is loose enough. The robot then pushes the block out of the tower, waits for the human's turn, and repeats.

Team: Peter Choi, Jaden Nguyen, Jim Phieffer, Lucas Zhou

---

## 0. Quick Start

Everything runs on the **lab Ubuntu machine** (ROS 2 Humble). Open the terminals in order, and run these two lines in **every** terminal before anything else:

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

**Before every session:** check that the force sensor's tunnel URL is still the one in `force/force/force.py` (`URL = "wss://....trycloudflare.com"`). It changes every time the tunnel restarts.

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
ros2 run planning main --ros-args -p gripper_length:=0.195 -p push_distance:=0.139 -p force_threshold:=170000 -p no_force_threshold:=115000
```

**Terminal 6: play**

```bash
ros2 run control main
```

This runs the autonomous game loop (section 4, Terminal 6). For each candidate block it runs goto → probe. If the probe rejects the block, it moves straight on to the next candidate. If the block is good, it runs push → home and then waits. **Make the human move, then press any key in this terminal** to start the robot's next turn. Ctrl-C stops it.

**One command by hand**, instead of the game loop:

```bash
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'home', block_level: 0, block_index: 0}"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'calib', block_level: 0, block_index: 0}"
ros2 service call /jenga_status std_srvs/srv/Trigger     # busy / done / failed + reason
```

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
├── planning/                 # motion server + IK/Cartesian planner + collision scene
│   ├── planning/main.py              # UR7e_Movement node: serves /jenga_command and /jenga_status
│   ├── planning/ik.py                # IKPlanner: /compute_ik, /compute_fk, /compute_cartesian_path
│   ├── planning/planning_scene_obstacles.py  # loads config/obstacles.yaml into MoveIt
│   ├── config/obstacles.yaml         # table / wall / computer / camera mount / gripper boxes
│   └── launch/lab5_bringup.launch.py # LEGACY (lab 5), not used
├── control/                  # game loop: picks blocks, probes, pushes, waits for the human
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
                                                         ▲   │──▶ MoveIt (/compute_ik, /compute_fk, /compute_cartesian_path)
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

A command is aborted, and the rest of its motion skipped, if any of the following happens: the TF lookup fails (tag not visible), IK fails for any waypoint, the straight-line path cannot be completed (less than 99 % of it is feasible), the controller rejects the trajectory or reports an error, the gripper service is missing, or the command name is unknown. The server keeps running after an abort, and the probe state is reset.

`control` treats a probe that ends with anything other than `Good block found!` as "skip this block". That string is `GOOD_BLOCK_MSG` in `control/control/main.py`, and it must match the text in `planning/planning/main.py`.

### Odd and even levels

Jenga layers alternate direction, so the robot works on them from two different sides:

| level | pusher points along | approaches from | wrist orientation |
|---|---|---|---|
| even (2, 4, 6 …) | +x | the −x side of the tower | default (pointing down) |
| odd (1, 3, 5 …) | +y | the −y side of the tower | rotated 90° about z (`self.quat`) |

When the next block needs the other orientation, `goto` first rises to the observation height, rotates there, and only then moves to the block.

### Commands

| command | what `planning main` does |
|---|---|
| `goto`  | On the first `goto`, looks up `base_link -> jenga` and caches it (later calls reuse the cache). Rotates the wrist first if needed (see above). Moves to the block's x/y at the current height, then straight up or down to the block's height. The pusher tip ends up 2 cm in front of the block's face. |
| `probe` | Records the current joint angles. Moves 30 mm into the block (+x on even levels, +y on odd) at 10 % speed. While it moves, a reading above `no_force_threshold` marks "contact", and a reading above `force_threshold` cancels the motion at once. Afterwards it always returns to the recorded pose and reports the result (table above). |
| `push`  | From the current pose: pushes `push_distance` into the block at 20 % speed. For an edge block (index 1 or 3), it then also sweeps one block width outward, away from the tower's center. Then it returns to where it started. |
| `home`  | Rises straight up to the observation height, then returns to the start pose recorded when `planning main` started. |
| `pull`  | Gripper pull from the even-level side (not updated for odd levels, not used by the game loop). Moves above the block, rotates the gripper, descends, closes the gripper, pulls 0.10 m in −x at 10 % speed, lifts, returns to the start pose. |
| `calib` | Moves the wrist straight above ArUco tag 1, so the fingertips are 5 cm above the tag. If they are not centered over the tag, the camera mount transform `G1` needs fixing. |

`home` and `calib` ignore `block_level` and `block_index`. `probe` and `push` use `block_level` to choose the direction, and `push` uses `block_index` for the edge sweep.

### Motion planning

Every move is a **straight line in Cartesian space** (`/compute_cartesian_path`, 5 mm steps), not a joint-space plan. The trajectory is then slowed down by the job's speed factor. IK is still computed for each waypoint, to check that it is reachable. Targets given as joint angles (the start pose, the probe start pose) are converted to a Cartesian pose with forward kinematics first. If less than 99 % of a straight line is feasible (collision, reach limit), the command aborts.

### TF tree

```
world -> base_link -> ... -> wrist_3_link -> camera_link -> camera_color_optical_frame -> ar_marker_1 -> jenga
                                         (jenga tf node)                               (aruco_node)    (jenga tf node)
```

* `wrist_3_link -> camera_link`: hard-coded camera mount transform (`G1` in `static_tf_transform.py`).
* `ar_marker_1 -> jenga`: tower frame = tag 1 shifted +0.15 m along the tag's x axis (`G2`).
* Only **marker ID 1** is used, and its size is hard-coded to **0.10 m** (`marker_size_map` in `aruco_node.py`). Other tags in view are skipped with a warning. The `marker_size: 0.15` in `aruco_parameters.yaml` is ignored.

---

## 3. Build

ROS 2 Humble (Python 3.10) on the **lab Ubuntu machines**. ROS is not installed on our Macs, so `colcon` only exists in the lab. On a Mac you can only edit code and check syntax:

```bash
python3 -m py_compile control/control/main.py planning/planning/main.py planning/planning/ik.py force/force/force.py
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
* MoveIt (`ur_moveit_config/ur_moveit.launch.py`, `ur_type:=ur7e`) with RViz, which also provides `/compute_ik`, `/compute_fk` and `/compute_cartesian_path`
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

**Before starting:** freedrive the arm to the observation pose, where the camera can see tag 1. When the node gets its first `/joint_states`, it records two things:

* the start pose (joint angles), which `home` and the end of `pull` return to;
* the wrist height at that moment (`home_pose`), which `home` and orientation changes in `goto` rise to.

```bash
ros2 run planning main
```

It switches to `scaled_joint_trajectory_controller`, prints the parameter values it is using, then serves `/jenga_command` and `/jenga_status`. It stays up between commands, so you only start it once.

**The tower pose is read once**, on the first `goto`, and cached for the rest of the session. If the tower moves, freedrive back to the observation pose and restart `planning main`.

Parameters (read once at startup, so restart the node to change them):

| parameter | default | type | meaning |
|---|---|---|---|
| `gripper_length` | 0.195 | float (m) | wrist_3_link → tool tip offset, used for heights |
| `push_distance` | 0.139 | float (m) | how far `push` goes in (block length + 2 cm) |
| `force_threshold` | 170000 | int | above this, `probe` cancels: block too tight |
| `no_force_threshold` | 115000 | int | above this, `probe` counts as "touched the block" |

```bash
ros2 run planning main --ros-args -p gripper_length:=0.2 -p push_distance:=0.145
ros2 run planning main --ros-args -p force_threshold:=180000 -p no_force_threshold:=120000
```

Lengths must be written as decimals (`0.0`, not `0`), and thresholds as integers (`180000`, not `180000.0`). Otherwise the node fails at startup with a parameter type error. Restarting the node also re-records the start pose, so freedrive back to the observation pose first.

### Terminal 6: the game loop

```bash
ros2 run control main
```

`control main` runs `run_autonomous()`:

1. Take the next block from the candidate list and remove it from the list for good.
2. `goto` it, then `probe` it.
3. If the probe rejects the block, go straight to the next candidate, without returning home.
4. If the block is good, `push` it, then `home`.
5. Wait for a key press (the human's turn), then go back to step 1.
6. Stop when no candidates are left (returning `home` first), or at the first `goto` / `probe` / `push` / `home` that **fails**.

The candidate list is hard-coded at the top of `run_autonomous()` in `control/control/main.py`. It covers levels 4–10, indices 1–3, bottom up:

```python
candidates = [
    (4, 1), (4, 2), (4, 3),
    (5, 1), ...
    (10, 1), (10, 2), (10, 3),
]
```

Edit that list to match the tower. With `--symlink-install`, no rebuild is needed. A block that was rejected once is not retried later in the same run.

The `commands`, `level` and `index` parameters are still declared, but the game loop does not use them. For single commands, use `ros2 service call` (below).

### Sending single commands by hand

Wait until `/jenga_status` says `success: true` before you send the next command, or it will be rejected. Do not run this while `control main` is running.

```bash
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'goto', block_level: 5, block_index: 2}"
ros2 service call /jenga_status std_srvs/srv/Trigger          # repeat until success: true
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'probe', block_level: 5, block_index: 2}"
ros2 service call /jenga_status std_srvs/srv/Trigger          # read the probe result in "message"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'push', block_level: 5, block_index: 2}"
ros2 service call /jenga_command command_msgs/srv/Command "{command: 'home', block_level: 0, block_index: 0}"
```

---

## 5. Standalone / debugging commands

| Command | What it does |
|---|---|
| `ros2 service call /jenga_status std_srvs/srv/Trigger` | Is the motion server busy, done, or failed (and why)? Also shows the last probe result |
| `ros2 service list \| grep -E "jenga_command\|jenga_status\|toggle_gripper\|compute_ik\|compute_fk\|compute_cartesian_path"` | Check that all required services are up |
| `ros2 topic echo /force` | Live force readings (needs `ros2 run force force`) |
| `ros2 topic hz /force` | How fast force readings arrive |
| `python3 force/force/client.py` | Print the raw sensor stream without ROS (needs `websockets`) |
| `ros2 service call /jenga_command command_msgs/srv/Command "{command: 'calib', block_level: 0, block_index: 0}"` | Fingertips go 5 cm above tag 1: a visual check of the camera calibration |
| `ros2 param list /cube_grasp` | Parameters of the running motion server |
| `ros2 param get /cube_grasp force_threshold` | Value it is actually using |
| `ros2 run planning ik` | IK + straight-line planning self-test from a fixed joint state (needs MoveIt running) |
| `ros2 run jenga tf` | Only the static TFs (camera mount + `jenga` frame) |
| `ros2 launch ros2_aruco aruco_recognition.launch.py` | Only the ArUco detector (needs the RealSense running) |
| `ros2 launch realsense2_camera rs_launch.py rgb_camera.color_profile:=1920x1080x30` | Only the camera |
| `ros2 topic echo /aruco_markers` | Check that tag 1 is detected |
| `ros2 run tf2_ros tf2_echo base_link jenga` | Where the robot thinks the tower is |
| `ros2 run tf2_tools view_frames` | Dump the TF tree to a PDF (compare with `frames_2026-11-25_*.pdf`) |
| `ros2 run ros2_aruco aruco_generate_marker --id 1 --size 500 --dictionary DICT_5X5_250` | Writes `marker_0001.png`. Print it so the black square is **10 cm** wide. |

**Smoke test after any change to `planning/main.py`:** send a misspelled command with `ros2 service call` (e.g. `command: 'gotoo'`). `/jenga_status` should show `Failed: unknown command 'gotoo'`, and the next real command should still be accepted.

**Probe test:** `goto` + `probe` a block you know is tight. You should see `Probe invalid: excessive force`, with the pusher backing out to where it started.

---

## 6. Constants and geometry (`planning/planning/main.py`)

The four values in the parameter table above are defined here as constants, and the constants are used as the parameter defaults. The rest can only be changed in code:

| Name | Value | Meaning |
|---|---|---|
| `PUSHER_LENGTH` | 0.16375 m | wrist_3_link → pusher tip, along the push direction |
| `Y_OFFSET` | 0.0 m | sideways correction, even levels only |
| `PRE_GRASP_CLEARANCE` | 0.10 m | hover height above the block before grasping (`pull`) |
| `BLOCK_HEIGHT / WIDTH / LENGTH` | 0.025 / 0.04 / 0.119 m | Jenga block size |
| `PULL_FROM` | 0.11 m | standoff from the tower origin in −x, used by `pull` |
| `PULL_AMT` | 0.10 m | how far `pull` drags the block |
| `-0.208` (in `go_to_callback`) | m | **hard-coded height of the tower's base in `base_link`** |

Block target used by `goto` (in `base_link`, tower origin `(x, y)` from the tag):

```
even level:  block_x = x − PUSHER_LENGTH − LENGTH/2 − 0.02
             block_y = y − 1.5·W + (index − 0.5)·W + Y_OFFSET     # index 1,2,3 → y−W, y, y+W
odd level:   block_x = x − 1.5·W + (index − 0.5)·W                # index 1,2,3 → x−W, x, x+W
             block_y = y − PUSHER_LENGTH − LENGTH/2 − 0.02
both:        block_z = −0.208 + (level − 0.5)·H
             wrist height = block_z + gripper_length
```

The tag only sets the tower's x and y; its z is ignored. If the table height or the robot mount changes, update `-0.208` in both branches of `go_to_callback`. The tower is assumed to be axis-aligned with `base_link` (`tower_rot` is read but not used).

---

## 7. Known issues / TODO

1. **Probe speed and distance.** The probe now moves 30 mm at 10 % speed (it was 1 %). The force cancel reacts later at this speed, so a tight block gets pushed a bit further before the arm stops. The log line still says "Starting 50 mm probe".
2. **`home_pose` is read inside the first `/joint_states` callback.** If TF is not available yet at that moment, the lookup throws and `planning main` exits at startup. If that happens, just start it again.
3. **One spike counts as contact.** `probe` reports a good block if *any* single reading crosses `no_force_threshold`, so noise can pass a block.
4. **Straight-line planning has no joint-jump check** (`jump_threshold = 0`). A path near a singularity could make a wrist joint flip quickly. If a move looks wrong, stop the robot and pick a different observation pose.
5. **The IK → target cache in `ik.py` is keyed by Python `id()`.** Entries for waypoints that never ran (after an abort) stay in the cache. In rare cases a later joint-angle target (start pose / probe start) could match a stale entry and go to the wrong place. Clearing `cartesian_targets` in `_abort()` would fix it.
6. **The force node blocks its own executor.** `read_serial` is a timer callback that never returns. Publishing works, but the node handles nothing else, and Ctrl-C may need a second press.
7. **The force sensor URL is hard-coded** in two files, and it changes whenever the Cloudflare tunnel restarts. It should become a ROS parameter.
8. **`valid_block` in `Command.srv` and the `/probe_force` publisher are unused.** The probe result only comes back through the `/jenga_status` message.
9. **`pull` was not updated** for odd levels or the hard-coded table height. The game loop does not use it.
10. **Dangling entry points.** `planning/setup.py` lists `tf`, `transform_cube_pose` and `gripper`, and `jenga/setup.py` lists `JointTrajectory` and `main`. None of these modules exist. `planning/launch/lab5_bringup.launch.py` depends on a `perception` package that is not in this repo.
11. `aruco_node.py` uses the pre-4.7 OpenCV API (`Dictionary_get`, `DetectorParameters_create`). It works with the lab machines' system OpenCV, not with the OpenCV 5 in `venv/`.
12. If `/jenga_command` is called while the server is busy, the request is rejected (`done: false`), not queued.
