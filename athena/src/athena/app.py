from olymp_shared.logging import configure_logging, get_logger

from athena import __version__
from athena.config import Settings


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log = get_logger("athena")
    log.info("starting", version=__version__)
    # TODO: scheduler, jobs, Telegram bot
