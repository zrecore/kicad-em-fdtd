# Setting up a farm worker on your machine

This guide is for a person who wants to lend their computer's GPU to someone else's emfdtd GPU farm, on Windows,
macOS or Linux, **with no assistant and without the source code**. Follow it from top to bottom.
For what the farm is, how it is protected and how it behaves, see `farm.md` in the same folder.

Two people are involved:

- **You**, the *worker owner*: your machine runs simulations for the farm. Your machine only connects **out**.
  It opens no port.
- **The coordinator owner**: runs the machine that keeps the queue. They give you a few details (section 3) and
  you give them the name you want your machine to have. Their part is described in section 9.

**Three ways to do the same thing:** this guide's plain commands; `emfdtd-farm setup` (a question-by-question
wizard in the terminal for sections 4 to 7, with a flag for every answer); and `emfdtd-farm gui` (a window with the
same steps, a status panel with Start and Stop, the checks, the settings and the log). The window needs Python with
Tk: it is included in the python.org and Windows installers; on Homebrew install `python-tk` for your Python
(`brew install python-tk@3.12`); on Debian and Ubuntu install `python3-tk`. If Tk is missing the window says so and
the commands still work.

## 1. Before you start

| You need | How to check it |
|---|---|
| **Python 3.9 or newer with TLS 1.3.** The farm refuses to run without TLS 1.3 and does not fall back to an older version. | `python3 -c "import ssl; print(ssl.OPENSSL_VERSION, ssl.HAS_TLSv1_3)"` must end with `True`. On Windows use `python -c ...`. The launcher in this folder looks for a suitable Python itself; if it finds none it tells you what to install. |
| **The `emfdtd` program for your machine** (a build for your operating system, from the coordinator owner or a release archive). | `emfdtd --version` prints `emfdtd 0.1.0` (or newer). On Windows run `emfdtd.exe --version`. |
| **A GPU with Vulkan 1.2 or newer and its driver.** | `emfdtd --list-devices` prints one line per GPU, for example `0  NVIDIA GeForce RTX 4060 Ti  uuid 99cbe8b6...  discrete  15.7 GiB  vulkan 1.4  driver NVIDIA 621.24`. A GPU marked `(below Vulkan 1.2: not usable)` cannot be offered. This command makes a Vulkan instance: run it when nobody is using the GPU. |
| **A network path out** to the coordinator's farm port (default `7420`). | Nothing to open on your side: no inbound firewall rule is needed. If your network blocks outgoing connections to that port, ask the coordinator owner for the address and port to use. |
| **A correct clock.** Certificates last 90 days and are checked against your clock. | Check the date and time, and the time zone. |

macOS note: the Python that comes with Xcode and the command-line tools does **not** have TLS 1.3. Install one with
`brew install python` or from python.org.

macOS note: macOS 15 asks before a program reaches other machines on your network (System Settings > Privacy &
Security > Local Network). If it asks about Python when the worker first connects, allow it. A worker started at
login (`agent autostart on`) needs that permission for the Python that runs it, even when Terminal has it: until it is
allowed, the agent's log shows `cannot reach the coordinator ...: OSError: [Errno 65] No route to host` while a start
from a Terminal works. `agent doctor` names the Python to allow.

## 2. Install the bundle

1. Unpack the archive anywhere you like (for example `C:\emfdtd-farm-agent` or `~/emfdtd-farm-agent`). Everything
   it needs is inside the folder; there is nothing to install and no packages to download.
2. Check that the files arrived intact: the file `SHA256SUMS` lists the expected checksums.
   macOS and Linux: `cd` into the folder and run `shasum -a 256 -c SHA256SUMS` (or `sha256sum -c SHA256SUMS`).
   Windows (PowerShell): `Get-FileHash tools\emfdtd_farm.py -Algorithm SHA256` and compare it with the line in the file.
3. Smoke test. macOS and Linux: `./emfdtd-farm status`. Windows: `emfdtd-farm.cmd status`.
   You should see:

   ```
   farm state folder: /Users/you/Library/Application Support/emfdtd/farm
     coordinator  off
     worker       off
     client       off
   ```

   Everything is **off**. Nothing runs, listens or connects until you turn it on. In the rest of this guide
   `emfdtd-farm` means that launcher (`./emfdtd-farm` or `emfdtd-farm.cmd`); you can put the folder on your PATH.
   If it prints `emfdtd-farm: no suitable Python found.`, install Python as it says and try again.

Where your farm identity lives (keep it private): `~/Library/Application Support/emfdtd/farm` on macOS,
`%APPDATA%\emfdtd\farm` on Windows, `~/.config/emfdtd/farm` on Linux. It holds your private key and is made readable by
your user only. It is not inside the bundle folder, so updating the bundle does not touch it.

## 3. What to get from the coordinator owner

Ask for these four things and for the name they will give your machine (letters, digits, `-`, `_` and `.` only):

1. the address and port where the **invitation** is open (for example `192.168.1.20:7421`),
2. the **one-time code** (looks like `ABCD-EFGH-JKLM`; it works once and expires in minutes),
3. the coordinator's **fingerprint** (sixteen groups of four characters). Compare it as read to you or sent on another
   channel; do not take it from the same place as the code if you can avoid it,
4. the address and port of the running **coordinator** (for example `192.168.1.20:7420`).

The coordinator owner opens the invitation only when you are ready, so do sections 4 and 5 first.

## 4. Turn the worker role on

```
emfdtd-farm enable worker
```

It describes what the role allows and asks you to type `enable worker` to confirm:

```
This machine may act as a farm worker: it will be able to connect OUT to a coordinator you enrol it with (it never listens) and run the solver on this machine's GPU for jobs that coordinator sends.
Type 'enable worker' to confirm:
```

After you confirm: `farm worker is on`. Add `--yes` to skip the question. (`emfdtd-farm setup` walks through
sections 4 to 7 with these questions in order, or use the window.)

## 5. Join the farm (enroll)

When the coordinator owner says the invitation is open, run:

```
emfdtd-farm enroll INVITE_HOST:PORT --fingerprint FINGERPRINT --code CODE --coordinator COORDINATOR_HOST:PORT
```

with the four things from section 3. The tool checks that the machine it reached has exactly that fingerprint
**before** it sends anything, then proves it knows the code without sending the code. On success:

```
enrolled as worker NAME. Next: emfdtd-farm worker --solver PATH --device NAME
```

Your private key and certificate are now in the farm folder. If it fails, see section 8.

## 6. Tell the farm which GPUs to offer, and how your GPU takes turns

First record which GPU(s) you offer. This runs the Vulkan device listing once, so do it when the GPU is free (the lock
mode below matters here). The `--solver` path is your `emfdtd` program; `--device` is a part of the GPU's name or the
start of its UUID from `emfdtd --list-devices`.

Now choose **how the GPU takes turns**. A worker never uses the GPU outside a turn, so you must pick exactly one:

| Your situation | Choose | What it does |
|---|---|---|
| **Nobody else uses this GPU.** It is a dedicated machine. | `--no-lock` | Runs jobs whenever they arrive. |
| **You, or other programs, also use this GPU** and there is a way to wait for your turn (a lock script, a queue). | `--lock-command COMMAND` | Every GPU call is run as `COMMAND the-solver arguments...`: your command waits for the turn, then runs what follows it, and returns when it is done. If the command needs options of its own (for example `nice -n 10`), put it in a small script and give the script's path, because option-like words are read as options of `emfdtd-farm`. |
| **The coordinator owner holds this GPU's turn** (the lock lives on their machine, for example a shared eGPU). | `--turn-from-coordinator` | The coordinator takes the turn before it offers a job and says so in the offer; the worker refuses any offer that does not say so. |

Record the devices once, in the same mode:

```
emfdtd-farm devices --solver /path/to/emfdtd --save --device "RTX 4060 Ti" --no-lock
```

(use `--lock-command ...` instead of `--no-lock` when you chose that mode; with `--turn-from-coordinator` run it
while you hold a turn and use `--no-lock`). It prints the GPUs it found and then `recorded 1 device(s) in ...`. The
worker announces these saved devices when it connects, so it never needs the GPU just to join; the live check that the
GPU is still there happens before every job, inside the turn.

### 6b. Offer this machine's CPU too (optional, off by default)

The farm can also run CPU jobs: dry runs (the model's checks, with `--mesh-edges` if asked) and CPU solves, sent with
`submit --cpu` or `--dry-run` (`docs/farm.md`, "CPU jobs"). To offer this machine's CPU as one more slot, update the
agent to a bundle of 2026-12-05 or later first (an older agent refuses the new settings), then:

```
emfdtd-farm agent configure --cpu-slot [--cpu-lock-command "CMD ... {job}"]
emfdtd-farm agent restart
```

`--cpu-lock-command` wraps each CPU job in your machine's own CPU queue, if you have one, so the farm's CPU jobs take
turns with your other heavy work; waiting in that queue does not count against the job's time ceiling. Without it the
farm's own `cpu:WORKER` turn is the only queue. A CPU slot on the coordinator's own machine adds no capacity when that
machine already runs its CPU work through the same queue.

### 6c. Run task jobs too (optional, off by default; read this first)

A task job is different from every other farm job: it runs **commands from the submitter's own source tree** (a
build, a test suite, a Python script) on this machine, as your user. `cmake` builds whatever the tree's
`CMakeLists.txt` says and `python3` runs whatever script it is given, so the list of allowed programs limits which
program starts, not what it does. Turn it on only on a machine whose owner trusts every device that has the `task`
grant (`docs/farm.md`, "Task jobs"). It needs the CPU slot (6b), an agent bundle with task jobs, and three things
from you:

```
emfdtd-farm agent configure --cpu-slot --task-jobs --task-commands cmake,ctest,python3 \
    [--task-capabilities msvc,openems] [--task-wrapper "cmd /c C:\farm\devshell.cmd"]
emfdtd-farm agent restart
```

or in `agent.json`: `"task_jobs": true`, `"task_commands": [...]` (bare program names; an empty list is refused),
optionally `"task_capabilities": [...]`, `"task_wrapper": [...]` and `"task_env": {"NAME": "value"}`. `python3` and
`python` always mean the agent's own Python. On Windows, where `cl`, `cmake` and `ninja` are only on PATH inside a
developer shell, give a wrapper that enters it and runs what follows, for example `devshell.cmd`:

```
@call "D:\VS2026\VC\Auxiliary\Build\vcvars64.bat" >nul
@%*
```

and add `msvc` to `--task-capabilities` (the worker probes nothing: it offers what you list). On macOS an agent started
at login has a short PATH: add `"task_env": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}` so `cmake` and `ninja` are found.
The coordinator owner must also add `"task"` to the submitting device's `may` list in `policy.json`; no device has it
by default.

### 6d. Give the agent its own Python (needed when task jobs import packages)

A task job's `python3` is the agent's own Python, so whatever its scripts import (numpy, for this repository's Gerber tools)
must be installed there. If the Python you run `emfdtd-farm` with refuses `pip install` with `externally-managed-environment`
(uv-managed Pythons, Homebrew's, most Linux distributions'), do not force it: make a virtual environment for the agent and
point the agent at it. The setting lives in `agent.json`, so every way of starting the agent uses it, with no wrapper script
and no system-wide variable.

Windows (Command Prompt; any Python 3.9+ with TLS 1.3 as the base, here the `py` launcher's 3.13):

```
py -3.13 -m venv C:\farm\agent-venv
C:\farm\agent-venv\Scripts\python.exe -m pip install numpy
emfdtd-farm agent configure --python C:\farm\agent-venv\Scripts\python.exe
emfdtd-farm agent doctor
emfdtd-farm agent restart
```

With uv instead: `uv venv --python <base python.exe> C:\farm\agent-venv`, then
`uv pip install --python C:\farm\agent-venv\Scripts\python.exe numpy`. macOS and Linux: `python3 -m venv ~/emfdtd-agent-venv`,
`~/emfdtd-agent-venv/bin/python -m pip install numpy`, `--python ~/emfdtd-agent-venv/bin/python`. Keep the venv outside the
bundle folder (an update replaces that folder). `agent doctor`'s `python` check confirms it runs, is 3.9 or newer and has
TLS 1.3, and `agent status` names the Python the worker runs on. The bundle must be new enough to know this setting: an
older agent refuses an `agent.json` that has it, so update the bundle (section 10) first. `--python ""` goes back to the
Python that runs `agent start`.

## 7. Start the worker

Optional limits of your own (the coordinator can only make them stricter, never looser): `--max-minutes N` (default 120),
`--max-steps N`, `--max-input-mb N`, `--max-tier essential|common|advanced|expert` and `--watchdog SECONDS` (default 20: if the
coordinator is silent that long, the solver is stopped).

```
emfdtd-farm worker --solver /path/to/emfdtd --device "RTX 4060 Ti" --no-lock --max-minutes 45
```

It prints `worker connecting out to HOST:PORT (Ctrl-C to stop)` and then stays quiet while it waits for jobs.
If the coordinator cannot be reached it keeps retrying with growing pauses (1 s up to 30 s) and prints one line per try
(`cannot reach the coordinator HOST:PORT: ...; next try in N s`).

- **Leave it running** in a terminal window, or run it in the background:
  macOS and Linux: `nohup emfdtd-farm worker ... > worker.log 2>&1 &` (stop it with `kill PID`);
  Windows: `start "" /B emfdtd-farm.cmd worker ... > worker.log 2>&1` (stop it in Task Manager), or simply leave a
  Command Prompt window open.
- **Stop it** with Ctrl-C in its window. Any job it is running is stopped and given back to the queue.
- It does **not** start by itself when the machine restarts unless you set that up.

The same, managed for you, with a saved configuration (`emfdtd-farm agent configure` saves the solver path, the
devices, the turn mode and the limits once; `agent start` then needs no options. Later, `agent configure` with only the
flags to change keeps everything else: `--max-minutes 90` alone raises the ceiling and nothing more; `--no-cpu-slot` and
`--no-task-jobs` switch those off; leaving a flag out never clears a limit: use the Farm window or `--json-in` for that.
An agent has this if `agent configure --help` lists `--no-cpu-slot`; an older bundle needs every setting given again):

```
emfdtd-farm agent doctor       checks Python, TLS 1.3, the solver, the devices, the enrolment and the coordinator
emfdtd-farm agent start        starts the worker in the background and returns
emfdtd-farm agent status       running or not, the last job, the last error
emfdtd-farm agent logs         the end of the worker's log
emfdtd-farm agent stop         stops it and any running job (the solver and its child processes too)
emfdtd-farm agent restart      stop, then start
emfdtd-farm agent configure --show     what is saved (add --json for a program to read)
emfdtd-farm agent configure --python PATH   the Python the worker runs on (section 6d; kept until you change it)
emfdtd-farm agent autostart on|off    start it when you log in (off by default; your choice; uses launchd on macOS, a systemd
                                      user service on Linux, Task Scheduler on Windows, and runs `agent start
                                      --wait-for-coordinator`)
```

At login the network may not be up yet, or the coordinator may be off: the start at login then starts the worker
anyway and it keeps trying by itself (one log line per try). A start you type, `agent start`, still stops at once and
says why. An autostart entry made before 2026-12-26 does not have this: run `agent autostart on` again to update it.

## 8. If something goes wrong

The exact messages the tool prints, and what to do:

| Message | What it means and what to do |
|---|---|
| `error: externally-managed-environment` when installing a package for task jobs | That Python is managed by uv, Homebrew or your distribution and refuses changes. Give the agent a venv of its own (section 6d); do not use `--break-system-packages`. |
| `agent doctor` fails the check "The agent's Python runs and has TLS 1.3" | The `python` in `agent.json` is missing, older than 3.9 or has no TLS 1.3 (the detail says which). Point it at a good one (`agent configure --python PATH`) or clear it with `--python ""`. `agent start` refuses until it passes. |
| `agent status` says "not connected" while the coordinator lists the worker online, and `agent start` takes 10 s to return | An agent bundle from before 2026-12-07 started through a launcher (a venv's `python.exe` on Windows runs the real Python as a child), so it matched the wrong pid. Update the bundle; until then trust `agent.status.json` or the coordinator's `queue`, and after `agent stop` check that no `emfdtd_farm.py worker` process is left. |
| `cannot reach the coordinator HOST:PORT: OSError: [Errno 65] No route to host (macOS: allow ... under System Settings > Privacy & Security > Local Network ...)` in the log of an agent started at login, while `agent start` from a Terminal works (macOS) | The Python that runs the agent does not have the Local Network permission (section 1, macOS note). Turn it on for that Python in System Settings > Privacy & Security > Local Network (`agent doctor` names it; it may be listed as "Python"), then `emfdtd-farm agent restart`. |
| `agent start` fails with `The coordinator is reachable: ...` and a fix that names the Local Network permission (macOS) | Same cause when the error is `[Errno 65] No route to host`, `[Errno 51]` or `[Errno 64]`; otherwise check the address, that the coordinator is running, and the firewall. |
| `the coordinator is not reachable yet (...): starting the agent anyway; it keeps trying ...` | Printed by the start at login (`--wait-for-coordinator`) when the network or the coordinator is not there yet. Nothing to do unless it never connects: then follow the fix at the end of the line (`agent status` shows the last error). |
| `emfdtd-farm: no suitable Python found.` | No Python 3.9+ with TLS 1.3 on this machine. Install one (python.org, `brew install python`, your distribution's python3) or set `EMFDTD_PYTHON` to the full path of one. |
| `cannot enable: this Python has no TLS 1.3 (... ); the farm requires it. Use a Python built with OpenSSL 1.1.1 or newer.` | The Python in use is too old or built with LibreSSL. Same fix; run `emfdtd-farm --which-python` to see which one the launcher picked. |
| `the farm worker is off. Turn it on in the Farm screen or with: emfdtd-farm enable worker` | You skipped section 4. Run `emfdtd-farm enable worker`. |
| `turn on the worker or client role first: emfdtd-farm enable worker\|client` | Same: enable the role before `enroll`. |
| `expected HOST:PORT, got '...'` | An address needs a port, for example `192.168.1.20:7421`. |
| `enrolment failed: could not reach the coordinator: ...` | The invitation address is wrong, the invitation is not open yet, or a firewall in between blocks outgoing connections to it. Check with the coordinator owner. |
| `enrolment failed: the coordinator's fingerprint is XXXX-..., not the one you gave: stop, this is not your coordinator` | **Stop.** The machine you reached is not the coordinator whose fingerprint you were given, or you mistyped it. Re-check the fingerprint with the coordinator owner before trying again. |
| `enrolment failed: the code was not accepted` | Wrong code. Each invitation allows only a few tries; the coordinator owner can create a new one. |
| `enrolment failed: no invitation is active` | The invitation expired, was used up, or has not been opened. Ask for a new one. |
| `this machine has no coordinator address: enrol it first (emfdtd-farm enroll ...)` | Section 5 has not been done (or the farm folder was deleted). |
| a Python error whose last line is `emfdtd_plugin.farm.pki.PkiError: no worker identity on this machine: enrol it first` | Same: your key and certificate are not in the farm folder. Do section 5 (the message is only shown as an error trace for now). |
| a Python error whose last line is `emfdtd_plugin.farm.pki.PkiError: this Python's TLS library (...) has no TLS 1.3, which the farm requires; use a Python built with OpenSSL 1.1.1 or newer` | The Python running the tool has no TLS 1.3 (any command but `status`, `enable` and `disable` needs it). Use the launcher (`emfdtd-farm`), which picks a suitable Python, or set `EMFDTD_PYTHON`. |
| `choose the GPUs to offer with --device (see `emfdtd-farm devices --solver ...`)` | `worker` needs `--device NAME`. |
| `give exactly one of: --lock-command ..., --turn-from-coordinator ..., or, only if nobody else uses this GPU, --no-lock` | Pick one turn mode (section 6), not none and not two. |
| `no recorded devices in ...: run `emfdtd-farm devices --solver ... --save --device NAME` first, with --lock-command ... or --no-lock ...` | Do the recording step in section 6. |
| `the solver could not list devices: ...` | `emfdtd --list-devices` failed. Run it by hand to see why (Vulkan driver missing or out of date, wrong `emfdtd` build). |
| The worker runs but never gets jobs; `emfdtd-farm worker` shows nothing more | Normal while idle. If the coordinator owner cannot see you in their device list, check your clock, your network path to the farm port, and that the owner has started the coordinator. The worker retries on its own. |

## 9. The coordinator owner's part

On the machine that keeps the queue (needs the `openssl` command-line tool, which macOS and Linux have):

```
emfdtd-farm enable coordinator
emfdtd-farm init --host 192.168.1.20            # once: creates the farm's certificate authority; prints the fingerprint
emfdtd-farm invite NAME --role worker --listen 192.168.1.20 --port 7421
```

`invite` prints the code and the fingerprint and listens on that one address until the device joins or ten minutes pass.
Send the worker owner the four things in section 3. Then run the coordinator:

```
emfdtd-farm serve --listen 192.168.1.20 --port 7420
```

Allow **one inbound port** (the `serve` port) from your LAN in the firewall, and the invitation port while an invitation
is open. `emfdtd-farm members` lists who has joined; `emfdtd-farm revoke worker NAME` removes a device for good, and its
certificate stops working at once.

If a worker's GPU is shared and its turn lives on the coordinator's machine, list it in `gates.json` in the coordinator's
farm folder, so the coordinator takes the turn for each job and releases it afterwards:

```json
{
  "NAME": {
    "hold":    ["sh", "/path/to/lock.sh", "hold",    "farm-{job}-{lease}", "{minutes}"],
    "release": ["sh", "/path/to/lock.sh", "release", "farm-{job}-{lease}"],
    "max_minutes": 45
  }
}
```

`hold` must print a line starting with `HOLDING` once it has the turn and keep it until `release` makes it exit. The
worker is then started with `--turn-from-coordinator`. Details, limits and the restart behavior: `farm.md`.

## 10. Updating and removing

- **Update the bundle:** stop the worker; unpack the new bundle into a **new** folder (do not overwrite the old one);
  run `emfdtd-farm status` from the new folder (your identity in the farm folder is picked up unchanged); start the worker
  again from the new folder (`emfdtd-farm agent doctor` first checks everything and `agent start` runs it itself).
  Update `emfdtd` itself without stopping: put the new program at a **new** path, run `emfdtd --version` and `emfdtd --build-info`
  (one line, `rev=<12 hex> dirty=0`: the commit it was built from; build from a clean checkout, the farm refuses jobs
  pinned to a solver that is dirty, stale or reports nothing, and an unpinned job is not sent to one, see "Is the solver the right build?" in `farm.md`), then `emfdtd-farm agent configure --solver NEW_PATH`: an idle worker switches to it at its next heartbeat and reconnects, so `queue` shows the new build (never copy over the path in use: the worker would not notice and would keep reporting the old build). The bundle says which commit it is (`BUNDLE_INFO` in its folder; `emfdtd-farm queue` shows it as `agent REV`) and `submit` warns when it is older than the farm code of the submitter's checkout. Update the bundle and the program together:
  a worker offers checkpoints (pause and resume at the time ceiling) only if its `emfdtd` lists `--checkpoint-dir` in the usage text
  (`emfdtd` with no arguments prints it), and a solver older than the voxelizer fix of 2026-11-26 gives different results for sheet copper.
- **Pause:** stop the worker. Nothing else needs to change.
- **Leave the farm:** stop the worker; run `emfdtd-farm disable worker`; ask the coordinator owner to run
  `emfdtd-farm revoke worker NAME`; delete the bundle folder; if you want your key gone too, delete the farm folder
  (section 2 says where it is).
