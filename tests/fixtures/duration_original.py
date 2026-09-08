"""Project-provided duration statistics baseline for behavior comparisons.

This fixture is covered by the project's root LICENSE.
"""

import os
import subprocess
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

# 并发线程数
MAX_WORKERS = os.cpu_count() * 4


def get_video_duration_with_ffmpeg(file_path):
    try:
        cmd = [
            'ffprobe',
            '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'json',
            str(file_path)
        ]
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding='utf-8'
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            return float(data['format']['duration'])
        else:
            print(f"⚠️  Failed to parse: {file_path}")
            return 0
    except Exception:
        print(f"⚠️  Error processing: {file_path}")
        return 0


def convert_seconds_to_decimal(seconds):
    total_hours = seconds / 3600
    total_minutes = seconds / 60
    return total_hours, total_minutes


def process_single_video(file_path):
    file_size_mb = file_path.stat().st_size / (1024 * 1024)
    duration = get_video_duration_with_ffmpeg(str(file_path))

    if duration > 0:
        hours, minutes = convert_seconds_to_decimal(duration)
        size_mb = round(file_size_mb, 2)

        # ==============================================
        # 秒数 100% 最高精度，无任何处理
        # ==============================================
        print(f"✅ {file_path.name} | {hours} 小时 / {minutes} 分钟 / {duration} 秒 | Size: {size_mb}MB")

        return {
            'path': str(file_path),
            'duration_seconds': duration,
            'duration_hours': hours,
            'duration_minutes': minutes,
            'size_mb': size_mb
        }
    return None


def calculate_total_video_duration(folder_path, video_extensions=None):
    if video_extensions is None:
        video_extensions = ['.mp4', '.avi', '.mov', '.mkv', '.flv', '.wmv', '.mpeg', '.mpg']

    print(f"🔍 正在扫描文件夹: {folder_path}")
    video_files = []
    for root, dirs, files in os.walk(folder_path):
        for file in files:
            file_path = Path(root) / file
            if file_path.suffix.lower() in video_extensions:
                video_files.append(file_path)

    if not video_files:
        print("❌ 未找到任何视频文件")
        return 0.0, []

    print(f"✅ 共找到 {len(video_files)} 个视频文件，开始统计...\n")

    total_duration = 0.0
    video_files_info = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(process_single_video, f) for f in video_files]
        for future in as_completed(futures):
            result = future.result()
            if result:
                total_duration += result['duration_seconds']
                video_files_info.append(result)

    return total_duration, video_files_info


def start_duration_stat():
    print("\n" + "=" * 60)
    print("📹 Video Duration Statistics")
    print("=" * 60)

    folder = input("Enter video folder path: ").strip()
    if not os.path.exists(folder):
        print(f"❌ Folder not found: {folder}")
        return

    try:
        subprocess.run(['ffprobe', '-version'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        print("\n❌ Error: ffprobe/ffmpeg not found! Please install ffmpeg first.")
        return

    total_sec, info = calculate_total_video_duration(folder)
    total_hours, total_minutes = convert_seconds_to_decimal(total_sec)

    print("\n" + "=" * 60)
    print("📊 最终统计结果")
    print("=" * 60)
    print(f"视频总数：{len(info)}")
    # ==============================================
    # 总秒数 100% 最高精度显示
    # ==============================================
    print(f"总时长：{total_hours} 小时 / {total_minutes} 分钟 / {total_sec} 秒")
    print("=" * 60)


if __name__ == '__main__':
    start_duration_stat()
