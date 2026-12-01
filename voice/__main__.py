import argparse
import json

import uvicorn

from .api import create_app
from .config import load_config


def main():
    parser = argparse.ArgumentParser(description="MatterPod offline voice service")
    parser.add_argument("--config")
    parser.add_argument("--list-devices", action="store_true")
    args = parser.parse_args()
    if args.list_devices:
        import sounddevice
        print(json.dumps(list(sounddevice.query_devices()), ensure_ascii=False, indent=2))
        return
    config = load_config(args.config)
    log_config = {
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"json": {"()": "voice.observability.JsonFormatter"}},
        "handlers": {"json": {"class": "logging.StreamHandler", "formatter": "json", "stream": "ext://sys.stderr"}},
        "loggers": {"uvicorn": {"handlers": ["json"], "level": config.logging.level, "propagate": False}},
    }
    uvicorn.run(create_app(config), host=config.api.host, port=config.api.port, workers=1, access_log=False, log_config=log_config)


if __name__ == "__main__":
    main()
