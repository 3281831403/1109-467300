"""
Tests for the explicit handoff of accepted upstream runs.

Scenario: an extract task handles two regions (north/south) and a
cleaning task is queued per accepted extract run. The runs the start
condition accepts are pinned with explicit handoff sheets so that
``Return`` hands off the return of exactly the accepted run -- even
if other runs of the same extract task finish in between, and even
if the accepted run is later withdrawn.
"""

import logging

import pytest
from redbird.logging import RepoHandler
from redbird.repos import MemoryRepo

from rocketry.args import Return
from rocketry.conditions import DependSuccess
from rocketry.core.handoff import RunHandoff
from rocketry.core.task import TaskRun
from rocketry.log.log_record import MinimalRunRecord
from rocketry.tasks import FuncTask


@pytest.fixture
def handoff_session(session):
    "Session with in-memory logs that track run ids"
    task_logger = logging.getLogger(session.config.task_logger_basename)
    task_logger.handlers = [RepoHandler(repo=MemoryRepo(model=MinimalRunRecord))]
    return session


def make_pipeline(session, deliveries, collected):
    "Create the extract (both regions) and north cleaning tasks"
    def extract():
        # The same extract task handles both regions, one delivery per run
        return deliveries.pop(0)

    def clean(src):
        collected.append(src)

    task_extract = FuncTask(
        extract,
        name="extract",
        execution="main",
        session=session,
    )
    task_clean = FuncTask(
        clean,
        name="clean north",
        parameters={"src": Return("extract")},
        start_cond=DependSuccess(depend_task="extract"),
        execution="thread",
        multilaunch=True,
        session=session,
    )
    return task_extract, task_clean


def get_success_run_ids(task):
    return [
        record.run_id
        for record in task.logger.get_records(action="success")
    ]


def start_and_wait(task):
    "Start the task and wait for its threads to finish"
    task.start()
    for run in task._run_stack:
        if run.is_thread:
            run.task.join()


def test_handoff_pins_accepted_runs(handoff_session):
    session = handoff_session
    deliveries = ["north-A1", "south-B1", "north-A2"]
    collected = []
    task_extract, task_clean = make_pipeline(session, deliveries, collected)

    # North A1 finishes first
    task_extract.start()
    a1_id, = get_success_run_ids(task_extract)

    # The north cleaning is queued: the start condition accepts A1
    # and lists it on an explicit handoff sheet
    assert task_clean.is_runnable()
    handoffs = task_clean._cond_handoffs
    assert len(handoffs) == 1
    assert handoffs[0] == RunHandoff(
        task_name="extract",
        action="success",
        created=handoffs[0].created,
        run_id=a1_id,
    )

    # Only then south B1 and north A2 finish
    task_extract.start()
    task_extract.start()
    b1_id, a2_id = get_success_run_ids(task_extract)[1:]

    # The same return value only belongs to the run that produced it
    assert task_extract._run_returns[a1_id] == "north-A1"
    assert task_extract._run_returns[b1_id] == "south-B1"
    assert task_extract._run_returns[a2_id] == "north-A2"

    # Another cleaning is queued, applying to make up north A2
    assert task_clean.is_runnable()
    handoffs = task_clean._cond_handoffs
    assert [handoff.run_id for handoff in handoffs] == [a1_id, a2_id]

    # The first queued cleaning is executed: the parameters are actually
    # fetched at the thread entry and the handoff still yields A1
    # (not the latest success B1/A2 of the same named task)
    start_and_wait(task_clean)
    assert task_clean.status == "success"
    assert collected == ["north-A1"]
    assert [handoff.run_id for handoff in task_clean._cond_handoffs] == [a2_id]

    # The second queued cleaning indeed gets A2
    start_and_wait(task_clean)
    assert task_clean.status == "success"
    assert collected == ["north-A1", "north-A2"]
    assert task_clean._cond_handoffs == []


def test_withdrawn_run_marked_failed_is_not_substituted(handoff_session):
    session = handoff_session
    deliveries = ["north-A1", "south-B1", "north-A2"]
    collected = []
    task_extract, task_clean = make_pipeline(session, deliveries, collected)

    # North A1 finishes and the north cleaning is queued with it
    task_extract.start()
    a1_id, = get_success_run_ids(task_extract)
    assert task_clean.is_runnable()
    handoff = task_clean._cond_handoffs[0]
    assert handoff.run_id == a1_id

    # A1 is withdrawn by the file acceptance: the same run is marked failed
    task_extract.log_failure(TaskRun(start=session.get_time(), task=None, run_id=a1_id))

    # South B1 and north A2 finish afterwards
    task_extract.start()
    task_extract.start()

    # The handoff must report A1 as unavailable instead of
    # falling back to B1 or A2
    task_run = TaskRun(start=session.get_time(), task=None, run_id="clean-run")
    task_run.handoffs = (handoff,)
    with pytest.raises(ValueError, match="no longer a successful run"):
        Return("extract").get_value(task=task_clean, session=session, task_run=task_run)

    # The queued cleaning fails and never receives another run's file
    start_and_wait(task_clean)
    assert task_clean.status == "fail"
    assert collected == []


def test_withdrawn_run_deleted_from_logs_is_not_substituted(handoff_session):
    session = handoff_session
    deliveries = ["north-A1", "south-B1", "north-A2"]
    collected = []
    task_extract, task_clean = make_pipeline(session, deliveries, collected)

    # North A1 finishes and the north cleaning is queued with it
    task_extract.start()
    a1_id, = get_success_run_ids(task_extract)
    assert task_clean.is_runnable()
    assert task_clean._cond_handoffs[0].run_id == a1_id

    # A1 is withdrawn by the file acceptance: the success record
    # of the run is removed from the in-memory logs
    repo = logging.getLogger(session.config.task_logger_basename).handlers[0].repo
    repo.filter_by(task_name="extract", action="success", run_id=a1_id).delete()

    # South B1 and north A2 finish afterwards
    task_extract.start()
    task_extract.start()

    # The queued cleaning fails and never receives another run's file
    start_and_wait(task_clean)
    assert task_clean.status == "fail"
    assert collected == []
