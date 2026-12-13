"""
配置管理模块
使用 pydantic-settings 管理应用配置
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """应用配置"""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False
    )

    # 服务配置
    app_name: str = "File Transit Service"
    app_version: str = "0.1.0"

    # 数据存储路径
    data_dir: Path = Path("/app/transit/data")

    # 服务端口（单一端口，读写分离由反向代理控制）
    port: int = 8000

    # 文件大小限制（字节），默认 5GB
    max_file_size: int = 5 * 1024 * 1024 * 1024

    # 安全配置
    remove_exec_permission: bool = True

    # 下载 Host 配置
    # 如果为空，则使用请求中的 host（referer host）
    # 如果配置了值，则使用配置的 host
    download_host: str = ""

    # 认证配置
    # 是否启用认证
    auth_enabled: bool = False

    # 读 token 列表（多个 token 用逗号分隔）
    # 用于下载文件和查询元信息
    read_tokens: str = ""

    # 写 token 列表（多个 token 用逗号分隔）
    # 用于上传文件
    write_tokens: str = ""

    # 接口访问统计配置
    api_stats_enabled: bool = True
    api_stats_retention_days: int = 30
    api_stats_lan_cidrs: str = ""
    api_stats_lan_hosts: str = ""

    # 语音分享（L2 防直链播放）配置
    # 短效播放票据 HMAC-SHA256 签名密钥；留空时仅在进程内存随机生成，不落盘到 data_dir
    voice_signing_secret: str = ""
    voice_ticket_ttl_seconds: int = 180
    voice_require_cookie: bool = True

    # 到期自动清盘配置（到期超过宽限期后删除磁盘内容文件，保留 .meta 作 410 墓碑）
    expiry_sweep_enabled: bool = True
    expiry_sweep_interval_seconds: int = 300
    expiry_grace_seconds: int = 300

    @property
    def read_token_list(self) -> list[str]:
        """获取读 token 列表"""
        if not self.read_tokens:
            return []
        return [token.strip() for token in self.read_tokens.split(",") if token.strip()]

    @property
    def write_token_list(self) -> list[str]:
        """获取写 token 列表"""
        if not self.write_tokens:
            return []
        return [token.strip() for token in self.write_tokens.split(",") if token.strip()]

    @property
    def api_stats_lan_cidr_list(self) -> list[str]:
        """获取额外允许的内网 CIDR 列表"""
        if not self.api_stats_lan_cidrs:
            return []
        return [item.strip() for item in self.api_stats_lan_cidrs.split(",") if item.strip()]

    @property
    def api_stats_lan_host_list(self) -> list[str]:
        """获取额外允许的内网 Host 列表"""
        if not self.api_stats_lan_hosts:
            return []
        return [item.strip() for item in self.api_stats_lan_hosts.split(",") if item.strip()]

    @property
    def effective_expiry_sweep_interval_seconds(self) -> int:
        """清盘轮询周期（运行时钳制 >= 5 秒）"""
        return max(5, int(self.expiry_sweep_interval_seconds))

    @property
    def effective_expiry_grace_seconds(self) -> int:
        """到期清盘宽限期（运行时钳制 >= 0 秒）"""
        return max(0, int(self.expiry_grace_seconds))


# 全局配置实例
settings = Settings()
