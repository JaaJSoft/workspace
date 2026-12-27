"""Greenlets of a gevent process each running an event loop of their own."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

from workspace.common import gevent_asyncio

ROOT = Path(gevent_asyncio.__file__).resolve().parents[2]

# Two greenlets ask a model at once, the way two requests of a web worker do,
# while a third one does what Django allows only outside an event loop.
WORKER = r"""
import json

from gevent import monkey

monkey.patch_all()

import asyncio
import os

import django
import gevent

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workspace.settings")
django.setup()

from django.utils.asyncio import async_unsafe
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from workspace.ai.services import llm
from workspace.ai.services.llm import run_prompt
from workspace.ai.prompts.base import prompt


async def answer(messages, info):
    await asyncio.sleep(0.3)
    return ModelResponse(parts=[TextPart("done")])


llm.get_model = lambda model=None: FunctionModel(answer)


def ask():
    return run_prompt(prompt("system", "question")).output


@async_unsafe
def query():
    return "queried"


def neighbour():
    gevent.sleep(0.1)
    return query()


# Resolving a name hands over to another greenlet in the middle of a task.
async def resolve():
    await asyncio.get_running_loop().getaddrinfo("localhost", 80)
    return "resolved"


jobs = [gevent.spawn(ask), gevent.spawn(ask), gevent.spawn(neighbour)]
gevent.joinall(jobs)
resolvers = [gevent.spawn(asyncio.run, resolve()) for _ in range(3)]
gevent.joinall(resolvers, timeout=10)
jobs += resolvers
print(json.dumps([job.value or repr(job.exception) for job in jobs]))
"""


class GeventAsyncioTests(unittest.TestCase):
    def test_a_model_call_leaves_the_other_greenlets_outside_its_loop(self):
        result = subprocess.run(
            [sys.executable, "-c", WORKER],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout.strip().splitlines()[-1]),
            ["done", "done", "queried", "resolved", "resolved", "resolved"],
        )
