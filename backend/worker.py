import argparse

from .core import Stores, utc_now
from .payments import deliver_one, dispatch_one, settle_one

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Drain locally queued purchases, provider deliveries and settlements"
    )
    parser.add_argument("run")
    stores = Stores(parser.parse_args().run)
    while True:
        dispatched = dispatch_one(stores, utc_now)
        delivered = deliver_one(stores)
        settled = settle_one(stores, utc_now)
        if not (dispatched or delivered or settled):
            break
