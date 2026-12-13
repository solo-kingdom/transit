#!/usr/bin/env python3
"""
文件中转服务管理工具
提供文件统计、列表与清理（含过期文件清理）等管理功能
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path


def get_data_dir() -> Path:
    """获取数据目录路径"""
    data_dir = os.getenv("DATA_DIR", "/app/transit/data")
    return Path(data_dir)


def get_meta_files(data_dir: Path, username: str | None = None) -> list[Path]:
    """
    获取所有 meta 文件

    未指定 username 时同时扫描扁平 data_dir 根目录与历史用户子目录（跳过 pages 与隐藏目录）。
    """
    meta_files: list[Path] = []

    if username:
        user_dir = data_dir / username
        if user_dir.exists():
            meta_files = sorted(user_dir.glob(".meta.*.json"))
        return meta_files

    meta_files.extend(data_dir.glob(".meta.*.json"))
    for sub_dir in data_dir.iterdir():
        if sub_dir.is_dir() and not sub_dir.name.startswith(".") and sub_dir.name != "pages":
            meta_files.extend(sub_dir.glob(".meta.*.json"))

    return sorted(set(meta_files))


def load_meta(meta_file: Path) -> dict | None:
    """加载 meta 文件，解析失败时返回 None"""
    try:
        with open(meta_file, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def get_file_path_from_meta(meta_file: Path) -> Path:
    """从 meta 文件路径获取对应的文件路径（.meta.{filename}.json -> {filename}）"""
    filename = meta_file.name[6:-5]
    return meta_file.parent / filename


def is_meta_expired(meta: dict, now: datetime | None = None) -> bool:
    """判断元信息记录是否已超过 expires_at"""
    raw = meta.get("expires_at")
    if not raw or not isinstance(raw, str):
        return False
    try:
        expires_at = datetime.fromisoformat(raw)
    except ValueError:
        return False

    current = now if now is not None else datetime.now(tz=expires_at.tzinfo)
    if current.tzinfo is None and expires_at.tzinfo is not None:
        current = current.replace(tzinfo=expires_at.tzinfo)
    elif current.tzinfo is not None and expires_at.tzinfo is None:
        current = current.replace(tzinfo=None)
    return current >= expires_at


def cmd_stats(args):
    """统计文件信息"""
    data_dir = get_data_dir()

    if not data_dir.exists():
        print(f"❌ 数据目录不存在: {data_dir}")
        sys.exit(1)

    meta_files = get_meta_files(data_dir, args.username)

    total_files = 0
    total_size = 0
    voice_files = 0
    expired_files = 0
    user_stats: dict[str, dict[str, int]] = {}

    for meta_file in meta_files:
        meta = load_meta(meta_file)
        if not meta:
            continue

        username = meta.get("username", "unknown")
        file_size = int(meta.get("file_size", 0) or 0)
        share_mode = meta.get("share_mode", "file")

        total_files += 1
        total_size += file_size
        if share_mode == "voice":
            voice_files += 1
        if is_meta_expired(meta):
            expired_files += 1

        if username not in user_stats:
            user_stats[username] = {
                "file_count": 0,
                "total_size": 0,
            }

        user_stats[username]["file_count"] += 1
        user_stats[username]["total_size"] += file_size

    print("\n" + "=" * 60)
    print("📊 文件统计信息")
    print("=" * 60)

    if args.username:
        print(f"\n👤 用户: {args.username}")
        if args.username in user_stats:
            stats = user_stats[args.username]
            print(f"   文件数: {stats['file_count']}")
            print(f"   总大小: {format_size(stats['total_size'])}")
        else:
            print("   无文件")
    else:
        print("\n📈 总体统计:")
        print(f"   总文件数: {total_files}")
        print(f"   语音分享数: {voice_files}")
        print(f"   已过期文件数: {expired_files}")
        print(f"   总大小: {format_size(total_size)}")
        print(f"   用户数: {len(user_stats)}")

        if args.detail and user_stats:
            print("\n👥 用户统计:")
            for username, stats in sorted(user_stats.items()):
                print(f"   {username}:")
                print(f"      文件数: {stats['file_count']}")
                print(f"      总大小: {format_size(stats['total_size'])}")

    print("=" * 60 + "\n")


def _select_clean_targets(
    meta_files: list[Path],
    *,
    cutoff_time: datetime | None,
    expired_only: bool,
) -> list[tuple[Path, dict]]:
    targets: list[tuple[Path, dict]] = []
    for meta_file in meta_files:
        meta = load_meta(meta_file)
        if not meta:
            continue

        if expired_only and not is_meta_expired(meta):
            continue

        if cutoff_time is not None:
            upload_time_str = meta.get("upload_time")
            if upload_time_str:
                try:
                    upload_time = datetime.fromisoformat(upload_time_str)
                    compare_cutoff = (
                        cutoff_time.replace(tzinfo=upload_time.tzinfo)
                        if upload_time.tzinfo is not None and cutoff_time.tzinfo is None
                        else cutoff_time
                    )
                    if upload_time > compare_cutoff:
                        continue
                except ValueError:
                    pass

        targets.append((meta_file, meta))
    return targets


def cmd_clean(args):
    """清理文件"""
    data_dir = get_data_dir()

    if not data_dir.exists():
        print(f"❌ 数据目录不存在: {data_dir}")
        sys.exit(1)

    cutoff_time = None
    if args.days is not None:
        cutoff_time = datetime.now() - timedelta(days=args.days)

    meta_files = get_meta_files(data_dir, args.username)
    targets = _select_clean_targets(
        meta_files,
        cutoff_time=cutoff_time,
        expired_only=bool(args.expired),
    )

    deleted_files = 0
    deleted_size = 0
    errors = 0

    print("\n" + "=" * 60)
    print("🗑️  文件清理")
    print("=" * 60)

    if args.username:
        print(f"\n👤 目标用户: {args.username}")
    else:
        print("\n👥 目标: 所有文件")

    if args.expired:
        print("⏳ 筛选条件: 仅已过期文件")

    if cutoff_time is not None:
        print(f"📅 时间范围: {cutoff_time.strftime('%Y-%m-%d %H:%M:%S')} 之前")
    elif not args.expired:
        print("📅 时间范围: 所有文件")

    if not targets:
        print("\n   没有匹配待清理的文件")
        print("=" * 60 + "\n")
        return

    if not args.force:
        print(f"\n⚠️  警告: 将要删除 {len(targets)} 个文件")
        confirm = input("确认删除? (yes/no): ")
        if confirm.lower() != "yes":
            print("❌ 取消删除")
            return

    for meta_file, _ in targets:
        try:
            file_path = get_file_path_from_meta(meta_file)

            if file_path.exists():
                file_size = file_path.stat().st_size
                file_path.unlink()
                deleted_size += file_size
                deleted_files += 1

            if meta_file.exists():
                meta_file.unlink()
        except OSError as e:
            print(f"❌ 删除失败: {meta_file.name} - {e}")
            errors += 1

    print("\n✅ 清理完成:")
    print(f"   删除文件数: {deleted_files}")
    print(f"   释放空间: {format_size(deleted_size)}")

    if errors > 0:
        print(f"   错误数: {errors}")

    print("=" * 60 + "\n")


def cmd_list(args):
    """列出文件"""
    data_dir = get_data_dir()

    if not data_dir.exists():
        print(f"❌ 数据目录不存在: {data_dir}")
        sys.exit(1)

    meta_files = get_meta_files(data_dir, args.username)

    print("\n" + "=" * 60)
    print("📁 文件列表")
    print("=" * 60)

    if args.username:
        print(f"\n👤 用户: {args.username}")

    if not meta_files:
        print("\n   无文件")
    else:
        print()
        for meta_file in sorted(meta_files):
            meta = load_meta(meta_file)
            if not meta:
                continue

            share_mode = meta.get("share_mode", "file")
            expires_raw = meta.get("expires_at")
            if expires_raw:
                status = " [已过期]" if is_meta_expired(meta) else ""
                expiry_desc = f"{expires_raw}{status}"
            else:
                expiry_desc = "永不过期"

            print(f"   📄 {meta.get('encoded_filename', 'unknown')}")
            print(f"      原始文件名: {meta.get('original_filename', 'unknown')}")
            print(f"      分享模式: {share_mode}")
            print(f"      大小: {format_size(meta.get('file_size', 0))}")
            print(f"      上传时间: {meta.get('upload_time', 'unknown')}")
            print(f"      过期时间: {expiry_desc}")
            print(f"      来源 IP: {meta.get('remote_address', 'unknown')}")
            print()

    print("=" * 60 + "\n")


def format_size(size_bytes: int) -> str:
    """格式化文件大小"""
    value = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if value < 1024.0:
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} PB"


def main():
    """主函数"""
    parser = argparse.ArgumentParser(
        description="文件中转服务管理工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 统计所有文件信息
  python manage.py stats

  # 列出所有文件（含 share_mode 与过期时间）
  python manage.py list

  # 清理所有已过期文件（无需等待天数）
  python manage.py clean --expired --force

  # 清理 7 天前的所有文件
  python manage.py clean --days 7
        """,
    )

    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    stats_parser = subparsers.add_parser("stats", help="统计文件信息")
    stats_parser.add_argument("-u", "--username", help="指定用户名")
    stats_parser.add_argument("--detail", action="store_true", help="显示详细统计")
    stats_parser.set_defaults(func=cmd_stats)

    clean_parser = subparsers.add_parser("clean", help="清理文件")
    clean_parser.add_argument("-u", "--username", help="指定用户名")
    clean_parser.add_argument("--days", type=int, help="清理指定天数前的文件")
    clean_parser.add_argument("--expired", action="store_true", help="仅清理已过期文件")
    clean_parser.add_argument("--force", action="store_true", help="强制删除，不需要确认")
    clean_parser.set_defaults(func=cmd_clean)

    list_parser = subparsers.add_parser("list", help="列出文件")
    list_parser.add_argument("-u", "--username", help="指定用户名")
    list_parser.set_defaults(func=cmd_list)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
