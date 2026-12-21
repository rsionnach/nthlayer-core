"""NthLayer core CLI."""
import argparse
import sys

from nthlayer_core import __version__


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser. Exposed so tests can introspect the surface
    without running ``main``'s side effects (see
    ``tests/test_deploying_doc_parity.py``)."""
    parser = argparse.ArgumentParser(prog="nthlayer-core", description="NthLayer core")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve_parser = sub.add_parser("serve", help="Start the core HTTP server")
    serve_parser.add_argument(
        "--host", default="127.0.0.1",
        help="interface to bind (default 127.0.0.1). Any non-loopback address "
        "needs NTHLAYER_CORE_TOKENS_FILE or --insecure-no-auth",
    )
    serve_parser.add_argument("--port", type=int, default=8000)
    serve_parser.add_argument(
        "--insecure-no-auth", action="store_true",
        help="serve every caller without a token, on any interface; logged at "
        "startup and reported by GET /whoami",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "serve":
        from nthlayer_core.auth import AuthConfigError
        from nthlayer_core.server import run_server

        try:
            run_server(host=args.host, port=args.port, insecure_no_auth=args.insecure_no_auth)
        except AuthConfigError as e:
            print(f"nthlayer-core: {e}", file=sys.stderr)
            sys.exit(2)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
