"""Start the simulator:  python run.py   then open http://127.0.0.1:5000

This also starts the scheduler thread that launches the automation bot
when a scheduled opening time arrives.
"""
import socket

from app import config, create_app
from automation.scheduler import Scheduler

app = create_app()


def port_is_free(host, port):
    """True if nothing is listening on host:port yet."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex((host, port)) != 0


if __name__ == "__main__":
    if not port_is_free(config.HOST, config.PORT):
        raise SystemExit(
            f"Port {config.PORT} is already in use. Close the other program "
            "(or an old run.py window) and try again."
        )

    scheduler = Scheduler(base_url=config.BASE_URL)
    scheduler.start()
    print(f"\nSmart Tatkal Booking Assistant (simulator) is running at {config.BASE_URL}")
    print("Press Ctrl+C to stop.\n")
    try:
        # 127.0.0.1 = only your own computer can reach it.
        app.run(host=config.HOST, port=config.PORT, debug=False)
    finally:
        scheduler.stop()