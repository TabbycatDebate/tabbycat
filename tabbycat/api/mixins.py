import operator
from copy import deepcopy

from django.db import transaction
from rest_framework import serializers
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import IsAdminUser

from actionlog.mixins import LogActionMixin
from actionlog.models import ActionLogEntry
from tournaments.models import Round, Tournament

from .permissions import IsAdminOrReadOnly, PerTournamentPermissionRequired, PublicIfReleasedPermission, PublicPreferencePermission


class APILogActionMixin(LogActionMixin):
    """
    """
    action_log_content_object_attr = 'obj'

    def get_change_data_from_serializer(self, serializer):
        """Return compact change metadata from serializer validated data."""
        validated_data = getattr(serializer, 'validated_data', None)
        if not validated_data:
            return None
        return {'changed_fields': list(validated_data.keys())}

    @transaction.atomic
    def perform_create(self, serializer):
        self.obj = serializer.save(**self.lookup_kwargs())
        if hasattr(self, 'action_log_type_created'):
            log_kwargs = {
                'type': self.action_log_type_created,
                'agent': ActionLogEntry.Agent.API,
            }
            change_data = self.get_change_data_from_serializer(serializer)
            if change_data is not None:
                log_kwargs['change_data'] = change_data
            self.log_action(**log_kwargs)

    def get_update_snapshot(self, serializer, instance):
        """Compare only writable fields involved in this update, never log their values."""
        # Read concrete values directly, including foreign key IDs. API display
        # fields may mask names or format values differently from the model.
        values = {
            field.name: deepcopy(field.value_from_object(instance))
            for field in instance._meta.concrete_fields if field.name in serializer.validated_data
        }
        for name, field in serializer.fields.items():
            if field.read_only or field.write_only:
                continue
            source = field.source_attrs[0] if field.source_attrs else name
            if source in values:
                continue
            # PATCH can remove members without submitting the corresponding add list.
            if source not in serializer.validated_data and 'remove_' + name not in serializer.validated_data:
                continue
            try:
                value = field.get_attribute(instance)
            except serializers.SkipField:
                value = None
            if isinstance(field, serializers.ManyRelatedField):
                # Ordering and repeated additions do not change membership.
                value = frozenset(obj.pk for obj in value)
            elif value is not None:
                value = field.to_representation(value)
            values[name if len(field.source_attrs) > 1 else source] = value
        return values

    @transaction.atomic
    def perform_update(self, serializer):
        if not hasattr(self, 'action_log_type_updated'):
            self.obj = serializer.save()
            return

        before = self.get_update_snapshot(serializer, serializer.instance)
        self.obj = serializer.save()
        # DRF normally invalidates these caches after perform_update returns.
        if getattr(self.obj, '_prefetched_objects_cache', None):
            self.obj._prefetched_objects_cache.clear()
        after = self.get_update_snapshot(serializer, self.obj)
        changed = [name for name in before if before[name] != after[name]]
        if changed:
            self.log_action(type=self.action_log_type_updated, agent=ActionLogEntry.Agent.API,
                            change_data={'changed_fields': changed})

    @transaction.atomic
    def perform_destroy(self, instance):
        self.obj = instance
        if hasattr(self, 'action_log_type_deleted'):
            self.log_action(type=self.action_log_type_deleted, agent=ActionLogEntry.Agent.API)
        instance.delete()

    def lookup_kwargs(self):
        return {}


class TournamentAPIMixin(APILogActionMixin):
    tournament_field = 'tournament'

    access_operator = operator.eq
    access_setting = True

    @property
    def model(self):
        return self.get_serializer_class().Meta.model

    @property
    def tournament(self):
        if not hasattr(self, "_tournament"):
            self._tournament = get_object_or_404(Tournament, slug=self.kwargs['tournament_slug'])
        return self._tournament

    def lookup_kwargs(self):
        return {self.tournament_field: self.tournament}

    def get_queryset(self):
        return self.model.objects.filter(**self.lookup_kwargs()).select_related(self.tournament_field)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['tournament'] = self.tournament
        return context


class RoundAPIMixin(TournamentAPIMixin):
    tournament_field = 'round__tournament'
    round_field = 'round'

    @property
    def round(self):
        if not hasattr(self, "_round"):
            self._round = get_object_or_404(Round, tournament=self.tournament, seq=self.kwargs['round_seq'])
        return self._round

    def lookup_kwargs(self):
        return {self.round_field: self.round}

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['round'] = self.round
        return context


class AdministratorAPIMixin:
    permission_classes = [IsAdminUser | PerTournamentPermissionRequired]


class TournamentPublicAPIMixin:
    permission_classes = [PublicPreferencePermission | PerTournamentPermissionRequired]


class OnReleasePublicAPIMixin(TournamentPublicAPIMixin):
    permission_classes = [PublicIfReleasedPermission | PerTournamentPermissionRequired]


class PublicAPIMixin:
    permission_classes = [IsAdminOrReadOnly | PerTournamentPermissionRequired]
