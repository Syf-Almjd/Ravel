"""
Database work runs in worker threads, never on the event loop, on every route. A route or dependency that takes a
database session is a plain function, which FastAPI runs in a worker thread, except the async handler below, which
hands its database work to the threadpool (the routes that ask the model take no session: they open one for each
step, in a worker thread); conftest's nothing_blocking_on_the_event_loop checks those as the
tests run them.
"""

import inspect
import sys

from fastapi.routing import APIRoute

import database

HAND_DATABASE_WORK_TO_THREADS = {"import_memories"}


def every(dependant):
    yield dependant
    for dependency in dependant.dependencies:
        yield from every(dependency)


def test_every_route_and_dependency_that_takes_a_database_session_runs_in_a_worker_thread():
    on_the_loop = set()
    for route in sys.modules["app"].app.routes:
        if not isinstance(route, APIRoute):
            continue
        for dependant in every(route.dependant):
            takes_db = any(dependency.call is database.get_db for dependency in dependant.dependencies)
            if takes_db and inspect.iscoroutinefunction(dependant.call):
                on_the_loop.add(dependant.call.__name__)
    assert on_the_loop == HAND_DATABASE_WORK_TO_THREADS
