import argparse
from pathlib import Path

from .server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the loopback fake CPA gateway")
    parser.add_argument("--log-dir", required=True, type=Path)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    with create_server(args.log_dir, args.port) as server:
        print(server.base_url, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
