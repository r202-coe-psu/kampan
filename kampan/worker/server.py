import asyncio
import datetime
import json
import pathlib


import os

import redis
from rq import Worker, Queue, Connection, SimpleWorker

from kampan import models

import logging

logger = logging.getLogger(__name__)

listen = ["default"]


class KampanWorker(SimpleWorker):
    def __init__(self, *args, **kwargs):
        settings = kwargs.pop("settings")
        super().__init__(*args, **kwargs)

        models.init_mongoengine(settings)


class WorkerServer:
    def __init__(self, settings):
        self.settings = settings

        redis_url = settings.get("REDIS_URL", "redis://localhost:6379")
        self.conn = redis.from_url(redis_url)

        # logging.basicConfig(format="%(asctime)s - %(message)s", level=logging.DEBUG)

    def run(self):
        # logging.getLogger("pymongo").setLevel(logging.WARNING)
        # logging.getLogger("pymongo.monitoring").setLevel(logging.WARNING)

        with Connection(self.conn):
            worker = KampanWorker(list(map(Queue, listen)), settings=self.settings)
            # scheduler ต้องเปิด ไม่งั้น job ที่ retry แบบเว้นช่วงจะค้างใน ScheduledJobRegistry
            worker.work(with_scheduler=True)
