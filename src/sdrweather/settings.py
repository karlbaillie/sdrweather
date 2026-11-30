"""Where the GUI gets its data from: CLI flags, environment, config file.

Kept free of GTK so it can be tested without a display.
"""
import json
import os

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8721


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "sdrweather", "gui.json")


def load(path=None):
    """Read the saved settings; anything unreadable is simply ignored."""
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(cfg, dict):
        return {}
    out = {}
    if isinstance(cfg.get("host"), str) and cfg["host"].strip():
        out["host"] = cfg["host"].strip()
    try:
        port = int(cfg.get("port"))
        if 0 < port < 65536:
            out["port"] = port
    except (TypeError, ValueError):
        pass
    if isinstance(cfg.get("local"), bool):
        out["local"] = cfg["local"]
    return out


def save(cfg, path=None):
    path = path or config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    return path


def resolve(cli_host=None, cli_port=None, cli_local=False, env=None, cfg=None):
    """Work out the data source.

    Precedence: --local, then --host, then SDRWEATHER_HOST/PORT, then the config
    file, then the default local collector. Returns a dict the GUI can act on.
    """
    env = os.environ if env is None else env
    cfg = load() if cfg is None else cfg

    if cli_local:
        return {"local": True, "host": None, "port": None}

    host = cli_host or env.get("SDRWEATHER_HOST") or cfg.get("host") or DEFAULT_HOST
    port = None
    for candidate in (cli_port, env.get("SDRWEATHER_PORT"), cfg.get("port")):
        try:
            port = int(candidate)
            break
        except (TypeError, ValueError):
            continue
    if port is None or not 0 < port < 65536:
        port = DEFAULT_PORT

    return {"local": False, "host": host.strip(), "port": port}


def label(target):
    """Short 'where is this coming from' string for the on-screen header."""
    if target.get("local"):
        return "local radio"
    return f"{target['host']}:{target['port']}"
