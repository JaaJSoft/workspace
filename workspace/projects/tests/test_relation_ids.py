"""Lists of related ids a task or a batch is written with."""

import uuid

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers

from workspace.projects.models import Label
from workspace.projects.serializers import TaskBatchEditSerializer, TaskSerializer
from workspace.projects.services.members import add_member
from workspace.projects.services.projects import create_project
from workspace.projects.services.tasks import create_task

from .base import ProjectTestMixin

User = get_user_model()


class _PerIdLabel(serializers.PrimaryKeyRelatedField):
    """What DRF does on its own: one lookup per identifier."""

    def get_queryset(self):
        return super().get_queryset().filter(project=self.context["project"])


class _PerIdLabels(serializers.Serializer):
    add_labels = _PerIdLabel(queryset=Label.objects.all(), many=True, required=False)


class RelationIdsTests(ProjectTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.labels = [
            self.project.labels.create(name=f"L{i}", color="#ff0000") for i in range(4)
        ]
        self.people = [
            User.objects.create_user(username=f"p{i}", email=f"p{i}@test.com")
            for i in range(4)
        ]
        for person in self.people:
            add_member(self.project, person)
        self.context = {"project": self.project}

    def _queries(self, serializer):
        with CaptureQueriesContext(connection) as ctx:
            self.assertTrue(serializer.is_valid(), serializer.errors)
        return len(ctx.captured_queries)

    def _batch(self, count):
        users = [person.pk for person in self.people[:count]]
        labels = [str(label.pk) for label in self.labels[:count]]
        data = {"assign": users, "add_labels": labels}
        return self._queries(TaskBatchEditSerializer(data=data, context=self.context))

    def _removal(self, count):
        users = [person.pk for person in self.people[:count]]
        labels = [str(label.pk) for label in self.labels[:count]]
        data = {"unassign": users, "remove_labels": labels}
        return self._queries(TaskBatchEditSerializer(data=data, context=self.context))

    def _task(self, count):
        task = create_task(self.project, self.admin, title="t")
        data = {
            "assignees": [person.pk for person in self.people[:count]],
            "labels": [str(label.pk) for label in self.labels[:count]],
        }
        serializer = TaskSerializer(task, data=data, partial=True, context=self.context)
        return self._queries(serializer)

    def test_a_batch_costs_the_same_whatever_number_of_ids_it_names(self):
        self.assertEqual(self._batch(2), self._batch(4))
        self.assertEqual(self._removal(2), self._removal(4))

    def test_a_task_costs_the_same_whatever_number_of_ids_it_names(self):
        self.assertEqual(self._task(2), self._task(4))

    def _answers(self, serializer_class, labels):
        serializer = serializer_class(data={"add_labels": labels}, context=self.context)
        if serializer.is_valid():
            return [label.pk for label in serializer.validated_data["add_labels"]]
        return serializer.errors

    def test_uuid_ids_answer_what_a_lookup_per_id_answers(self):
        first, second = (str(label.pk) for label in self.labels[:2])
        elsewhere = create_project(self.admin, name="Elsewhere")
        foreign = str(elsewhere.labels.create(name="F", color="#00ff00").pk)
        unknown = str(uuid.uuid4())
        cases = [
            [second, first],
            [first.upper(), "{" + second + "}"],
            [first, foreign],
            [first, unknown],
            ["zzz"],
            [unknown, "zzz"],
            ["zzz", unknown],
            [5],
            [2**200],
            [True],
            [None],
            [""],
            [{"uuid": first}],
        ]
        for labels in cases:
            with self.subTest(labels=labels):
                self.assertEqual(
                    self._answers(TaskBatchEditSerializer, labels),
                    self._answers(_PerIdLabels, labels),
                )

    def test_someone_the_project_no_longer_reaches_can_still_be_unassigned(self):
        task = create_task(self.project, self.admin, title="t")
        gone = User.objects.create_user(username="gone", email="gone@test.com")
        task.assignees.add(gone)
        stranger = User.objects.create_user(username="stranger", email="s@test.com")
        serializer = TaskBatchEditSerializer(
            data={"unassign": [gone.pk, self.people[0].pk]}, context=self.context
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["unassign"], [gone, self.people[0]])
        refused = TaskBatchEditSerializer(
            data={"unassign": [stranger.pk]}, context=self.context
        )
        self.assertFalse(refused.is_valid())
        self.assertEqual(refused.errors["unassign"][0].code, "does_not_exist")
