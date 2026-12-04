"""Workflow entry point.

  python -m src.moderation run --listen 1500   # generate if due, then react to buttons live
  python -m src.moderation publish             # publish an approved meme to Instagram
  python -m src.moderation should-continue     # exit 0 if a decision is still awaited today
"""
import argparse
import os
import sys

from src import pipeline


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', nargs='?', default='run', choices=['run', 'publish', 'should-continue'])
    parser.add_argument('--listen', type=int, default=int(os.getenv('LISTEN_SECONDS', '1500')))
    args = parser.parse_args(argv)
    if args.mode == 'should-continue':
        return 0 if pipeline.should_continue() else 1
    if args.mode == 'publish':
        pipeline.publish_approved()
        return 0
    chat = pipeline.telegram('getChat', {'chat_id': str(pipeline.TELEGRAM_CHAT_ID).strip()})
    if str(chat['id']) != str(pipeline.TELEGRAM_CHAT_ID).strip():
        raise RuntimeError('TELEGRAM_CHAT_ID must contain the numeric chat ID, not a username')
    pipeline.run(args.listen, int(os.getenv('GENERATE_AFTER_HOUR_IST', '9')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
