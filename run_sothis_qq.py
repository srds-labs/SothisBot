"""Dedicated server launcher. No production dotenv or old bot plugins."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent


def read_profile(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        keys = {"schema_version", "allowed_users", "allowed_groups", "card_catalog"}
        version = data.get('schema_version')
        if version in {2, 3}:
            keys |= {'verified_admin_users', 'receive_non_at'}
        if version == 3:
            keys |= {'accept_joined_groups'}
        if set(data) != keys or type(version) is not int or version not in {1, 2, 3}:
            raise ValueError
        if version == 3 and type(data['accept_joined_groups']) is not bool:
            raise ValueError
        users = data["allowed_users"]
        groups = data['allowed_groups']
        if (not isinstance(users, list) or not isinstance(groups, list)
                or not (users or groups or data.get('accept_joined_groups', False))
                or any(not isinstance(value, str) or not value.strip() or value.startswith('REPLACE_') for value in users + groups)
                or not isinstance(data['card_catalog'], str)):
            raise ValueError
        if version == 1 and (len(users) != 1 or groups):
            raise ValueError
        if version in {2, 3} and (not isinstance(data['verified_admin_users'], list)
                or any(not isinstance(value, str) or value not in users for value in data['verified_admin_users'])
                or type(data['receive_non_at']) is not bool):
            raise ValueError
        if data["card_catalog"] and not Path(data["card_catalog"]).is_file():
            raise ValueError
        return data
    except (OSError, ValueError, TypeError, KeyError):
        raise ValueError("sothis-qq local profile is missing or invalid") from None


def credential(directory, name):
    try:
        value = (directory / name).read_text(encoding="utf-8")
        if not value or value != value.strip() or len(value) > 4096 or "\x00" in value:
            raise ValueError
        return value
    except (OSError, ValueError):
        raise ValueError("sothis-qq systemd credential is missing or invalid") from None


def configuration(home, credential_directory):
    # A new mapping ignores inherited SOTHIS_QQ allowlists and credentials.
    profile = read_profile(home / ".config/sothis-qq/profile.json")
    return {
        "SOTHIS_QQ_ENABLED": "true", "SOTHIS_QQ_SANDBOX": "false",
        "SOTHIS_QQ_APP_ID": credential(credential_directory, "sothis-qq-app-id"),
        "SOTHIS_QQ_APP_SECRET": credential(credential_directory, "sothis-qq-app-secret"),
        "SOTHIS_QQ_TOKEN": "",
        "SOTHIS_QQ_ALLOWED_USERS": json.dumps(profile["allowed_users"]),
        "SOTHIS_QQ_ALLOWED_GROUPS": json.dumps(profile['allowed_groups']),
        "SOTHIS_QQ_ADMIN_USERS": json.dumps(profile.get('verified_admin_users', [])),
        "SOTHIS_QQ_RECEIVE_NON_AT": str(profile.get('receive_non_at', True)).lower(),
        "SOTHIS_QQ_ACCEPT_JOINED_GROUPS": str(profile.get('accept_joined_groups', False)).lower(),
        "SOTHIS_QQ_CARD_CATALOG": profile["card_catalog"],
    }


def main():
    # -I ignores PYTHONPATH; add only this reviewed release.
    sys.path.insert(0, str(ROOT))
    from sothis_bot.qq_official.diagnostics import Diagnostics
    diagnostic = Diagnostics(lambda line: print(line, flush=True), SimpleNamespace(matched=False))
    diagnostic.phase = "sothis_qq_configuration"
    sink = None
    nonebot = None
    try:
        directory = os.environ.get("CREDENTIALS_DIRECTORY")
        if not directory or not Path(directory).is_absolute():
            raise ValueError("Start sothis-qq through its dedicated user service")
        from sothis_bot.qq_official.config import PilotConfig
        config = PilotConfig.from_env(configuration(Path.home(), Path(directory)))
        diagnostic.phase = "sothis_qq_initialize"
        import nonebot
        from sothis_bot.qq_official.gateway import SothisQQAdapter
        from qq_bot import initialize
        nonebot.logger.remove()
        sink = nonebot.logger.add(diagnostic.sink, level="ERROR", format=lambda record: "{level}",
                                 backtrace=False, diagnose=False)
        initialize(nonebot, config)
        driver = nonebot.get_driver()
        driver.register_adapter(SothisQQAdapter)
        from sothis_bot.qq_official.plugin import register
        from sothis_bot.services.card_catalog import CardCatalog
        from sothis_bot.qq_official.runtime_services import build_services, build_migration_queries
        catalog = CardCatalog(config.catalog_path) if config.catalog_path else None
        services = build_services(Path.home(), Path(directory), catalog)
        from sothis_bot.qq_official.chat import load_chat
        account = load_chat(Path.home(), Path(directory), config.app_id)
        for_mai = account is not None and account.maimai
        services['chat'] = None if for_mai else account
        if (Path.home() / 'sothis-mai/instance/gateway.json').is_file():
            try:
                from sothis_bot.qq_official.mai_chat import load_mai
                mai = load_mai(Path.home(), config.app_id, account if for_mai else None, admins=config.admins)
                if mai:
                    services['mai'] = mai
                    driver.on_startup(mai.start)
                    driver.on_shutdown(mai.close)
            except Exception:
                print('sothis-qq: maimai unavailable', flush=True)
        services['queries'] = build_migration_queries(Path.home(), catalog, price_backend=services.get('price_backend'),
                                                       config=config, credential_directory=Path(directory))
        register(config, **services)

        @driver.on_bot_connect
        async def connected(bot):
            print(f'sothis-qq connected; configured C2C users={len(config.users)}, groups={len(config.groups)}, admins={len(config.admins)}, group_access={"joined" if config.accept_joined_groups else "configured"}.', flush=True)

        diagnostic.phase = "sothis_qq_runtime"
        print("sothis-qq starting; no original bot plugins or collection tasks loaded.", flush=True)
        nonebot.run()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        diagnostic.report(exc)
        return 1
    finally:
        if nonebot is not None and sink is not None:
            nonebot.logger.remove(sink)


if __name__ == "__main__":
    raise SystemExit(main())
