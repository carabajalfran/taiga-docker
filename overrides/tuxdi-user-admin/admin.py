import re

from django.contrib.admin.utils import NestedObjects
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.db.models import Q
from django.utils import timezone

from taiga.auth.token_denylist.models import OutstandingToken, DenylistedToken
from taiga.projects.models import Project
from taiga.projects.tasks.models import Task
from taiga.projects.userstories.models import UserStory
from taiga.projects.issues.models import Issue
from taiga.projects.epics.models import Epic
from taiga.projects.milestones.models import Milestone
from taiga.projects.history.models import HistoryEntry
from taiga.projects.history.services import (
    get_last_snapshot_for_key,
    make_key_from_model_object,
    take_snapshot,
)
from taiga.users.admin import UserAdmin


WORK_MODELS = (Task, UserStory, Issue, Epic)
PRESERVED_MODELS = (*WORK_MODELS, Project, Milestone, HistoryEntry)


def may_delete(request):
    user = request.user
    return user.is_active and user.is_staff and user.is_superuser


def markdown_text(value):
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|>~<>&])", r"\\\1", " ".join(value.split()))


def unassign_and_record(users, actor):
    users_by_id = {user.pk: user for user in users}
    ids = set(users_by_id)
    for model in WORK_MODELS:
        matches = Q(assigned_to_id__in=ids)
        if model is UserStory:
            matches |= Q(assigned_users__id__in=ids)
        item_ids = list(model.objects.filter(matches).order_by().values_list("pk", flat=True).distinct())
        items = model.objects.filter(pk__in=item_ids).select_for_update().order_by("pk")
        for item in items:
            removed = set()
            if item.assigned_to_id in ids:
                removed.add(item.assigned_to_id)
            if model is UserStory:
                removed.update(item.assigned_users.filter(pk__in=ids).values_list("pk", flat=True))
            if not removed:
                continue

            # Ensure the comment appears as a change even for imported items without history.
            if get_last_snapshot_for_key(make_key_from_model_object(item))[0] is None:
                take_snapshot(item, user=actor)

            names = []
            for pk in sorted(removed):
                user = users_by_id[pk]
                names.append(markdown_text(f"{user.get_full_name()} (@{user.username}, ID {pk})"))
            if item.assigned_to_id in removed:
                item.assigned_to_id = None
            if model is UserStory:
                item.assigned_users.remove(*removed)
            item.version += 1
            item.modified_date = timezone.now()
            model.objects.filter(pk=item.pk).update(
                assigned_to_id=item.assigned_to_id,
                version=item.version,
                modified_date=item.modified_date,
            )
            take_snapshot(
                item,
                user=actor,
                comment="Cuenta(s) eliminada(s) desde administración. Asignación retirada: "
                + ", ".join(names)
                + ". Se conservaron los demás responsables.",
            )


class TracedUserAdmin(UserAdmin):
    def has_delete_permission(self, request, obj=None):
        return (
            may_delete(request)
            and (obj is None or obj.pk != request.user.pk)
            and super().has_delete_permission(request, obj)
        )

    def get_deleted_objects(self, objs, request):
        objs = list(objs)
        deleted, counts, permissions, protected = super().get_deleted_objects(objs, request)
        if may_delete(request) and objs and all(isinstance(obj, self.model) for obj in objs):
            # Tokens are read-only in their own admin. Permit only their cascade on account deletion.
            permissions.discard(str(OutstandingToken._meta.verbose_name))
            permissions.discard(str(DenylistedToken._meta.verbose_name))
        return deleted, counts, permissions, protected

    def _delete_accounts(self, request, ids):
        if not may_delete(request) or request.user.pk in ids:
            raise PermissionDenied("Only a superuser may delete another account.")
        using = router.db_for_write(self.model)
        with transaction.atomic(using=using):
            users = list(self.model.objects.using(using).filter(pk__in=ids).select_for_update().order_by("pk"))
            if not users:
                return
            _, _, permissions, protected = self.get_deleted_objects(users, request)
            if permissions or protected:
                raise PermissionDenied("Account deletion has protected dependencies.")
            collector = NestedObjects(using=using)
            collector.collect(users)
            if any(collector.model_objs.get(model) for model in PRESERVED_MODELS):
                raise PermissionDenied("Account deletion would remove project work or history.")
            unassign_and_record(users, request.user)
            self.model.objects.using(using).filter(pk__in=[user.pk for user in users]).delete()

    def delete_model(self, request, obj):
        self._delete_accounts(request, [obj.pk])

    def delete_queryset(self, request, queryset):
        self._delete_accounts(request, list(queryset.values_list("pk", flat=True)))
