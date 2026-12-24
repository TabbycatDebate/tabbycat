from django.contrib.auth import get_user_model
from django.db import transaction
from django.forms.formsets import DELETION_FIELD_NAME
from django.utils.translation import gettext as _

from tournaments.models import Round, Tournament
from utils.misc import get_ip_address

from .models import ActionLogEntry
from .privacy import anonymous_subject

User = get_user_model()


class LogActionMixin:
    """Mixin for views that log an action in the action log when a form is
    successfully submitted.

    Views using this mixin should specify an `action_log_type` and, if
    applicable, an `action_log_content_object_attr`. The mixin will add an
    `ActionLogEntry` instance when the form is successfully submitted.

    This mixin is best used with views that also derive from `FormMixin`
    somehow. For forms that don't, they can call `self.log_action()` explicitly.
    """

    action_log_type = None
    action_log_content_object_attr = None

    def get_action_log_type(self):
        """Returns the value that should go in the type field of the
        ActionLogEntry instance. The default implementation returns
        self.action_log_type. Subclasses may override this method.
        """
        return self.action_log_type

    def get_action_log_content_object(self):
        """Returns the content object that should be stored in this action.
        The default implementation looks in `self.action_log_content_object_attr`,
        and if present, it grabs `getattr(self, self.action_log_content_object_attr)`.
        For example, if the `action_log_content_object_attr` class attribute is
        set to "adj_feedback", it grabs `self.adj_feedback`.

        If `action_log_content_object_attr` is not provided, and there is a
        `round` or `tournament` property, it returns the result of
        one of these calls, in that order. Therefore, subclasses need not set
        `action_log_content_object_attr` if the correct content object is a
        Round or Tournament.

        If none of those three are available, it returns None.

        Subclasses can override this method to return the content object
        to be stored with the action log entry.
        """
        if self.action_log_content_object_attr is not None:
            return getattr(self, self.action_log_content_object_attr)
        elif hasattr(self, 'round') and isinstance(self.round, Round):
            return self.round
        elif hasattr(self, 'tournament') and isinstance(self.tournament, Tournament):
            return self.tournament
        else:
            return None

    def get_action_log_fields(self, **kwargs):
        """Returns a dict that should be passed as keyword arguments to the
        `ActionLogEntry` instance.

        The default implementation adds the following:
            - the `type` field, from `get_action_log_type()`
            - the `content_object` field, from `get_action_log_content_object()`
            - the `tournament` field if there is a valid `tournament` property
            - the `round` field if there is a valid `round` property
            - the `user` field if there is a valid user

        If overriding this method, subclasses should call the super() method.

        Note that the `ip_address` field is filled in `log_action()` calls.
        """
        kwargs.setdefault('type', self.get_action_log_type())
        kwargs.setdefault('content_object', self.get_action_log_content_object())

        if hasattr(self, 'round') and isinstance(self.round, Round):
            kwargs.setdefault('round', self.round)

        if hasattr(self, 'tournament') and isinstance(self.tournament, Tournament):
            kwargs.setdefault('tournament', self.tournament)

        if hasattr(self.request, 'user') and isinstance(self.request.user, User):
            kwargs.setdefault('user', self.request.user)

        return kwargs

    def get_change_data_from_form(self, form):
        """Return compact change metadata from a bound form, if available."""
        changed_data = getattr(form, 'changed_data', None)
        if changed_data:
            return {'changed_fields': list(changed_data)}
        return None

    def log_action(self, **kwargs):
        """Logs the action. Subclasses can call this if the class doesn't
        have `FormMixin`. If keyword arguments are provided, they override the
        keyword arguments provided by `get_action_log_fields()`, except for
        `ip_address`, which cannot be overridden.

        Callers may pass `object_repr` or `change_data` to override the values
        that would otherwise be inferred.
        """
        ip_address = get_ip_address(self.request)
        action_log_fields = self.get_action_log_fields()
        action_log_fields.update(kwargs)
        return ActionLogEntry.objects.log(ip_address=ip_address, **action_log_fields)

    # If these methods exist, add `self.log_action()` to them.
    # (If they don't, this should be harmless.)

    @transaction.atomic
    def form_valid(self, form):
        log_kwargs = {}
        change_data = self.get_change_data_from_form(form)
        if change_data is not None:
            log_kwargs['change_data'] = change_data
        self.log_action(**log_kwargs)
        return super().form_valid(form)

    @transaction.atomic
    def formset_valid(self, formset):
        # Validation can mutate even a deleted form's instance. Keep the stored
        # values and primary key independently of the instance Django deletes.
        deleted = set(formset.deleted_forms)
        originals = formset.get_queryset().in_bulk([
            form.instance.pk for form in deleted if form.instance.pk is not None
        ])
        changes = []
        for form in formset.forms:
            if form in deleted:
                obj = originals.get(form.instance.pk)
                if obj is not None:
                    changes.append((obj, {'operation': 'deleted', 'object_repr': str(obj)}))
            elif form.has_changed():
                changes.append((form.instance, {
                    'operation': 'created' if form.instance._state.adding else 'updated',
                    'changed_fields': [name for name in form.changed_data if name != DELETION_FIELD_NAME],
                }))

        response = self.save_formset(formset)
        # New instances now have IDs and their many-to-many relations are saved.
        for obj, item in changes:
            item.update(content_type=obj._meta.label_lower, object_id=obj.pk)
            if anonymous_subject(obj):
                item['object_repr'] = _('Redacted')
            elif item['operation'] != 'deleted':
                item['object_repr'] = str(obj)
        if changes:
            self.log_formset_changes(changes)
        return response

    def save_formset(self, formset):
        """Views with custom persistence override this instead of formset_valid."""
        return super().formset_valid(formset)

    def log_formset_changes(self, changes):
        self.log_action(change_data={'items': [item for _, item in changes]})
