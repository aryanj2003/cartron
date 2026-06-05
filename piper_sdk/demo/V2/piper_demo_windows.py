#!/usr/bin/env python3
# -*- coding:utf-8 -*-

import argparse
import math
import os
import subprocess
import sys
import time

from piper_sdk import C_PiperInterface_V2

RAD_TO_MDEG = 57295.7795
GRIPPER_SCALE = 1_000_000


def configure_windows_usb_dlls():
    """Help pyusb find libusb on common Windows Python/Conda layouts."""
    search_roots = []
    for root in (os.environ.get("CONDA_PREFIX"), sys.prefix, os.environ.get("VIRTUAL_ENV")):
        if root and root not in search_roots:
            search_roots.append(root)

    for root in search_roots:
        dll_dir = os.path.join(root, "Library", "bin")
        if not os.path.isdir(dll_dir):
            continue
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(dll_dir)
        elif dll_dir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")


def resolve_interface(port: str):
    if port.isdigit() or port.lower() == "gs_usb":
        return "gs_usb", port if port.isdigit() else "0"
    return "slcan", port


def connect_piper(port: str, bitrate: int):
    interface, channel = resolve_interface(port)
    print(f"[demo] Connecting over {interface} on {channel} @ {bitrate} bps")
    piper = C_PiperInterface_V2(can_name=channel, can_interface=interface)
    piper.ConnectPort(can_init=True, bitrate=bitrate)
    time.sleep(1.0)
    return piper, interface, channel


def wait_for_feedback(piper, timeout_s: float):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        status = piper.GetArmStatus()
        joints = piper.GetArmJointMsgs()
        if getattr(status, "time_stamp", 0) > 0 or getattr(joints, "time_stamp", 0) > 0:
            return True
        time.sleep(0.1)
    return False


def enable_piper(piper, timeout_s: float):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if piper.EnablePiper():
            piper.MotionCtrl_2(0x01, 0x01, 30, 0x00)
            return True
        time.sleep(0.1)
    return False


def maybe_speak_windows(text: str):
    if not text:
        return
    escaped_text = text.replace("'", "''")
    command = [
        "powershell",
        "-Command",
        (
            "Add-Type -AssemblyName System.Speech; "
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak("
            f"'{escaped_text}')"
        ),
    ]
    try:
        subprocess.run(command, check=False)
    except OSError as exc:
        print(f"[demo] Speech skipped: {exc}")


def send_pose(piper, pose, speed: int, delay_s: float):
    joints = [round(value * RAD_TO_MDEG) for value in pose[:6]]
    gripper = min(max(abs(round(pose[6] * GRIPPER_SCALE)), 0), 100000)
    piper.MotionCtrl_2(0x01, 0x01, speed, 0x00)
    piper.JointCtrl(*joints)
    piper.GripperCtrl(gripper, 1000, 0x01, 0)
    time.sleep(delay_s)


def interpolate_pose(piper, start_pose, end_pose, steps: int, speed: int, delay_s: float):
    for idx in range(steps):
        alpha = (idx + 1) / steps
        pose = [s + (e - s) * alpha for s, e in zip(start_pose, end_pose)]
        send_pose(piper, pose, speed, delay_s)


def run_wave_demo(piper, speed: int, cycles: int, say_text: str):
    start_pose = [0.0] * 7
    wave_base = [0.0, 0.2, 0.0, 0.5, 0.0, 0.0, 0.0]

    print("[demo] Moving to start pose")
    for _ in range(20):
        send_pose(piper, start_pose, speed, 0.02)

    print("[demo] Lifting into wave pose")
    interpolate_pose(piper, start_pose, wave_base, steps=80, speed=speed, delay_s=0.02)

    maybe_speak_windows(say_text)

    print("[demo] Sending wave trajectory")
    points_per_cycle = 40
    wave_amp = 0.5
    for idx in range(cycles * points_per_cycle):
        theta = (idx / points_per_cycle) * 2 * math.pi
        pose = list(wave_base)
        pose[4] = math.sin(theta) * wave_amp
        pose[5] = math.cos(theta) * (wave_amp * 0.3)
        send_pose(piper, pose, speed, 0.02)

    print("[demo] Returning to rest pose")
    return_pose = list(wave_base)
    return_pose[4] = 0.0
    return_pose[5] = 0.0
    interpolate_pose(piper, return_pose, start_pose, steps=80, speed=speed, delay_s=0.02)
    for _ in range(20):
        send_pose(piper, start_pose, speed, 0.02)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Windows Piper demo runner that checks CAN and then sends demo commands."
    )
    parser.add_argument(
        "--port",
        default="0",
        help="CAN port. Use '0' for the first gs_usb/candleLight adapter, or 'COM5' for slcan.",
    )
    parser.add_argument("--bitrate", type=int, default=1000000, help="CAN bitrate.")
    parser.add_argument(
        "--feedback-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for robot feedback before aborting the demo.",
    )
    parser.add_argument(
        "--enable-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait while enabling the arm.",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only verify the CAN link and robot feedback. Do not send demo motion.",
    )
    parser.add_argument(
        "--demo",
        choices=["wave"],
        default="wave",
        help="Demo to send after CAN preflight passes.",
    )
    parser.add_argument("--speed", type=int, default=30, help="Joint demo speed percentage.")
    parser.add_argument("--cycles", type=int, default=4, help="Wave cycles to execute.")
    parser.add_argument(
        "--say",
        default="Hello there! I am Piper.",
        help="Optional Windows speech line for the wave demo. Use an empty string to disable speech.",
    )
    return parser


def main():
    configure_windows_usb_dlls()
    args = build_parser().parse_args()

    piper = None
    try:
        piper, interface, channel = connect_piper(args.port, args.bitrate)
        print(f"[demo] CAN open succeeded via {interface}:{channel}")

        if not wait_for_feedback(piper, args.feedback_timeout):
            print(
                "[demo] CAN adapter opened, but no robot feedback arrived before timeout. "
                "Check robot power, wiring, and that no other app owns the adapter."
            )
            return 2

        print("[demo] Robot feedback detected")

        if args.check_only:
            print("[demo] Preflight complete. Skipping motion because --check-only was set.")
            return 0

        if not enable_piper(piper, args.enable_timeout):
            print("[demo] Failed to enable the arm before timeout.")
            return 3

        print("[demo] Arm enabled. Sending demo messages now.")
        if args.demo == "wave":
            run_wave_demo(piper, speed=args.speed, cycles=args.cycles, say_text=args.say)
        print("[demo] Demo finished successfully.")
        return 0
    finally:
        if piper is not None:
            try:
                piper.DisconnectPort()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
