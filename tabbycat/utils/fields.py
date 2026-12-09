from functools import cache

from django import forms
from django.contrib.postgres.fields import ArrayField
from django.db.models import ForeignKey


class ChoiceArrayField(ArrayField):
    """
    Reference: https://gist.github.com/danni/f55c4ce19598b2b345ef
    See also: https://code.djangoproject.com/ticket/27704
    """

    def formfield(self, **kwargs):
        defaults = {
            'form_class': forms.TypedMultipleChoiceField,
            'choices': self.base_field.choices,
        }
        defaults.update(kwargs)

        # Skip our parent's formfield implementation completely as we don't
        # care for it.
        return super(ArrayField, self).formfield(**defaults)


class CachedModelChoiceField(forms.ModelChoiceField):
    """Cache rendered choices per field and validate submissions against the queryset."""

    @forms.ModelChoiceField.queryset.setter
    def queryset(self, queryset):
        forms.ModelChoiceField.queryset.fset(self, queryset)

        @cache
        def rendered_choices():
            choices = [('', self.empty_label)] if self.empty_label is not None else []
            if queryset is not None:
                iterator = self.iterator(self)
                choices.extend(iterator.choice(obj) for obj in queryset)
            return choices

        # Keep the supplied queryset so rendering can reuse prefetched objects.
        self.choices = rendered_choices


class LabelByNameModelChoiceField(forms.ModelChoiceField):
    """ModelChoiceField that uses `obj.name` rather than `str(obj)` for labels."""

    def label_from_instance(self, obj):
        return obj.name


class LabelByNameForeignKey(ForeignKey):
    """ForeignKey that uses `obj.name` rather than `str(obj)` for labels."""

    def formfield(self, **kwargs):
        defaults = {'form_class': LabelByNameModelChoiceField}
        defaults.update(kwargs)
        return super().formfield(**defaults)
