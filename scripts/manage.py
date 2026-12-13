#!/usr/bin/env python3
"""
文件中转服务管理工具
提供文件统计、列表、单文件删除与清理（含过期/清盘墓碑清理）等管理功能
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


def _is_safe_encoded_name(encoded_name: str) -> bool:
    """校验编码文件名是否为单个普通路径段，且非隐藏/统计库文件"""
    return (
        bool(encoded_name)
        and encoded_name == Path(encoded_name).name
        and not encoded_name.startswith(".")
        and encoded_name not in {"stats.db", "stats.db-wal", "stats.db-shm"}
    )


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


def is_tombstone(meta_file: Path, meta: dict) -> bool:
    """判断元信息记录是否为内容已清盘的 410 墓碑"""
    if meta.get("content_purged_at"):
        return True
    return is_meta_expired(meta) and not get_file_path_from_meta(meta_file).exists()


def get_actual_disk_size(meta_file: Path) -> int:
    """读取磁盘上现存内容文件的真实字节数（已清盘墓碑记为 0）"""
    file_path = get_file_path_from_meta(meta_file)
    try:
        return file_path.stat().st_size if file_path.exists() else 0
    except OSError:
        return 0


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
    purged_tombstones = 0
    user_stats: dict[str, dict[str, int]] = {}

    for meta_file in meta_files:
        meta = load_meta(meta_file)
        if not meta:
            continue

        username = meta.get("username", "unknown")
        disk_size = get_actual_disk_size(meta_file)
        share_mode = meta.get("share_mode", "file")

        total_files += 1
        total_size += disk_size
        if share_mode == "voice":
            voice_files += 1
        if is_meta_expired(meta):
            expired_files += 1
        if is_tombstone(meta_file, meta):
            purged_tombstones += 1

        if username not in user_stats:
            user_stats[username] = {
                "file_count": 0,
                "total_size": 0,
            }

        user_stats[username]["file_count"] += 1
        user_stats[username]["total_size"] += disk_size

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
        print(f"   已清盘墓碑数: {purged_tombstones}")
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
    deleted_metas = 0
    cleaned_tombstones = 0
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
        print(f"\n⚠️  警告: 将要删除 {len(targets)} 条记录")
        confirm = input("确认删除? (yes/no): ")
        if confirm.lower() != "yes":
            print("❌ 取消删除")
            return

    for meta_file, meta in targets:
        try:
            tombstone = is_tombstone(meta_file, meta)
            file_path = get_file_path_from_meta(meta_file)

            if file_path.exists():
                file_size = file_path.stat().st_size
                file_path.unlink()
                deleted_size += file_size
                deleted_files += 1

            if meta_file.exists():
                meta_file.unlink()
                deleted_metas += 1
                if tombstone:
                    cleaned_tombstones += 1
        except OSError as e:
            print(f"❌ 删除失败: {meta_file.name} - {e}")
            errors += 1

    print("\n✅ 清理完成:")
    print(f"   删除文件数: {deleted_files}")
    print(f"   清理元信息/墓碑数: {deleted_metas}（其中已清盘墓碑: {cleaned_tombstones}）")
    print(f"   释放空间: {format_size(deleted_size)}")

    if errors > 0:
        print(f"   错误数: {errors}")

    print("=" * 60 + "\n")


def cmd_list(args):
    """列出文件"""
    data_dir = get_data_dir()

    if not data_dir.exists():
        if args.as_json:
            print(json.dumps({"error": f"数据目录不存在: {data_dir}"}, ensure_ascii=False))
        else:
            print(f"❌ 数据目录不存在: {data_dir}")
        sys.exit(1)

    meta_files = get_meta_files(data_dir, args.username)
    entries: list[dict[str, object]] = []

    for meta_file in sorted(meta_files):
        meta = load_meta(meta_file)
        if not meta:
            continue

        expired = is_meta_expired(meta)
        tombstone = is_tombstone(meta_file, meta)
        if tombstone:
            status_tag = "[已过期·已清盘墓碑]"
            status_code = "purged_tombstone"
        elif expired:
            status_tag = "[已过期·待清盘]"
            status_code = "expired_pending_purge"
        else:
            status_tag = ""
            status_code = "active"

        entries.append(
            {
                "encoded_filename": meta.get("encoded_filename", "unknown"),
                "original_filename": meta.get("original_filename", "unknown"),
                "token": meta.get("token", ""),
                "title": meta.get("title", ""),
                "protected": bool(meta.get("protected", True)),
                "share_mode": meta.get("share_mode", "file"),
                "file_size": int(meta.get("file_size", 0) or 0),
                "disk_size": get_actual_disk_size(meta_file),
                "upload_time": meta.get("upload_time", "unknown"),
                "expires_at": meta.get("expires_at"),
                "content_purged_at": meta.get("content_purged_at"),
                "expired": expired,
                "tombstone": tombstone,
                "status": status_code,
                "status_label": status_tag or "正常",
                "remote_address": meta.get("remote_address", "unknown"),
            }
        )

    if args.as_json:
        print(json.dumps(entries, ensure_ascii=False, indent=2))
        return

    print("\n" + "=" * 60)
    print("📁 文件列表")
    print("=" * 60)

    if args.username:
        print(f"\n👤 用户: {args.username}")

    if not entries:
        print("\n   无文件")
    else:
        print()
        for item in entries:
            expires_raw = item["expires_at"]
            status_tag = "" if item["status"] == "active" else f" [{item['status_label'][1:-1]}]"
            if expires_raw:
                expiry_desc = f"{expires_raw}{status_tag}"
            elif status_tag:
                expiry_desc = f"永不过期{status_tag}"
            else:
                expiry_desc = "永不过期"

            print(f"   📄 {item['encoded_filename']}")
            print(f"      原始文件名: {item['original_filename']}")
            print(f"      分享模式: {item['share_mode']}")
            print(f"      访问凭据: {item['token'] or '(无)'}")
            print(f"      标题: {item['title'] or '(无)'}")
            print(f"      受保护: {'是' if item['protected'] else '否'}")
            print(
                f"      大小: {format_size(int(item['file_size']))} "
                f"(磁盘: {format_size(int(item['disk_size']))})"
            )
            print(f"      上传时间: {item['upload_time']}")
            print(f"      过期时间: {expiry_desc}")
            print(f"      来源 IP: {item['remote_address']}")
            print()

    print("=" * 60 + "\n")


def _emit_delete_error(as_json: bool, message: str) -> None:
    if as_json:
        print(json.dumps({"deleted": False, "error": message}, ensure_ascii=False))
    else:
        print(f"❌ {message}")


def _find_delete_target(
    data_dir: Path,
    *,
    token: str | None,
    encoded: str | None,
) -> tuple[Path, dict] | None:
    for meta_file in get_meta_files(data_dir):
        meta = load_meta(meta_file)
        if not meta:
            continue
        if token is not None and meta.get("token") == token:
            return meta_file, meta
        if encoded is not None and (
            meta.get("encoded_filename") == encoded
            or meta_file.name == f".meta.{encoded}.json"
        ):
            return meta_file, meta
    return None


def cmd_delete(args):
    """按 token 或 encoded_filename 删除单个文件与元信息"""
    if args.as_json and not args.yes:
        _emit_delete_error(True, "--json 模式必须同时传入 --yes")
        sys.exit(1)

    data_dir = get_data_dir()
    if not data_dir.exists():
        _emit_delete_error(args.as_json, f"数据目录不存在: {data_dir}")
        sys.exit(1)

    if args.encoded is not None and not _is_safe_encoded_name(args.encoded):
        _emit_delete_error(args.as_json, f"非法编码文件名: {args.encoded}")
        sys.exit(1)

    target = _find_delete_target(data_dir, token=args.token, encoded=args.encoded)
    if target is None:
        _emit_delete_error(args.as_json, "未找到匹配的文件或元信息记录")
        sys.exit(1)

    meta_file, meta = target

    if not args.yes:
        print("\n⚠️  即将永久删除以下记录:")
        print(f"   原始文件名: {meta.get('original_filename', '')}")
        print(f"   编码文件名: {meta.get('encoded_filename', '')}")
        print(f"   分享模式: {meta.get('share_mode', 'file')}")
        if meta.get("title"):
            print(f"   标题: {meta['title']}")
        confirm = input("确认删除? (yes/no): ")
        if confirm.strip().lower() != "yes":
            print("❌ 取消删除")
            return

    file_path = get_file_path_from_meta(meta_file)
    content_removed = False
    try:
        if file_path.exists():
            file_path.unlink()
            content_removed = True
    except FileNotFoundError:
        content_removed = False
    except OSError as e:
        _emit_delete_error(args.as_json, f"删除内容文件失败: {e}")
        sys.exit(1)

    try:
        if meta_file.exists():
            meta_file.unlink()
    except OSError as e:
        _emit_delete_error(args.as_json, f"删除元信息文件失败: {e}")
        sys.exit(1)

    payload = {
        "deleted": True,
        "share_mode": meta.get("share_mode", "file"),
        "title": meta.get("title", ""),
        "original_filename": meta.get("original_filename", ""),
        "file_size": int(meta.get("file_size", 0) or 0),
        "upload_time": meta.get("upload_time", ""),
        "content_removed": content_removed,
        "was_expired": is_meta_expired(meta),
    }

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False))
        return

    print("\n✅ 删除成功:")
    print(f"   分享模式: {payload['share_mode']}")
    print(f"   原始文件名: {payload['original_filename']}")
    if payload["title"]:
        print(f"   标题: {payload['title']}")
    print(f"   文件大小: {format_size(int(payload['file_size']))}")
    print(f"   已移除内容文件: {'是' if content_removed else '否（已清盘墓碑）'}")
    print(f"   删除前已过期: {'是' if payload['was_expired'] else '否'}")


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
  # 统计所有文件信息（含已清盘墓碑数）
  python manage.py stats

  # 列出所有文件（含 token、title、protected 与状态标记）
  python manage.py list
  python manage.py list --json

  # 按凭据或编码文件名删除单个文件
  python manage.py delete --token <token> --yes --json
  python manage.py delete --encoded <encoded_filename> --yes

  # 清理所有已过期文件及墓碑
  python manage.py clean --expired --yes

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
    clean_parser.add_argument(
        "--force",
        "--yes",
        dest="force",
        action="store_true",
        help="强制删除，不需要确认",
    )
    clean_parser.set_defaults(func=cmd_clean)

    list_parser = subparsers.add_parser("list", help="列出文件")
    list_parser.add_argument("-u", "--username", help="指定用户名")
    list_parser.add_argument("--json", dest="as_json", action="store_true", help="以 JSON 格式输出")
    list_parser.set_defaults(func=cmd_list)

    delete_parser = subparsers.add_parser("delete", help="删除单个文件或语音分享")
    delete_group = delete_parser.add_mutually_exclusive_group(required=True)
    delete_group.add_argument("--token", help="访问凭据")
    delete_group.add_argument("--encoded", help="编码文件名")
    delete_parser.add_argument("--yes", action="store_true", help="跳过交互确认直接删除")
    delete_parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="以 JSON 格式输出结果（需配合 --yes）",
    )
    delete_parser.set_defaults(func=cmd_delete)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
