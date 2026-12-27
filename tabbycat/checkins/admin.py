from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from utils.admin import ModelAdmin

from .models import DebateIdentifier, Event, Identifier, PersonIdentifier, VenueIdentifier


class BarcodeForm(forms.ModelForm):
    barcode = forms.CharField(label=_("Barcode ID"), required=False, max_length=6,
        validators=[Identifier.validate_alphanumeric],
        help_text=_("Enter six digits or leave blank for no barcode."))

    identifier = None
    can_delete_barcode = False
    can_change_barcode = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.identifier and 'barcode' in self.fields:
            self.initial['barcode'] = self.identifier.barcode
            self.fields['barcode'].disabled = not self.can_change_barcode

    def clean_barcode(self):
        barcode = self.cleaned_data['barcode']
        if 'barcode' not in self.changed_data:
            return barcode
        if barcode:
            if Identifier.objects.filter(barcode=barcode).exists():
                raise forms.ValidationError(_("This barcode is already in use."))
        elif self.identifier:
            if not self.can_delete_barcode:
                raise forms.ValidationError(_("You don't have permission to remove this barcode."))
            if self.identifier.event_set.exists():
                raise forms.ValidationError(_("A barcode with check-in history cannot be removed here."))
        return barcode


class BarcodeAdmin(ModelAdmin):
    form = BarcodeForm

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        identifier_model = self.model.checkin_identifier.related.related_model
        identifier_admin = self.admin_site.get_model_admin(identifier_model)
        identifier = getattr(obj, 'checkin_identifier', None)
        form.identifier = identifier
        if identifier and identifier_admin.has_view_or_change_permission(request, identifier):
            form.can_change_barcode = identifier_admin.has_change_permission(request, identifier)
            form.can_delete_barcode = identifier_admin.has_delete_permission(request, identifier)
        elif identifier or not identifier_admin.has_add_permission(request):
            form.base_fields.pop('barcode', None)
        return form

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if 'barcode' not in form.changed_data:
            return
        barcode = form.cleaned_data['barcode']
        if not barcode:
            form.identifier.delete()
        elif form.identifier:
            form.identifier.barcode = barcode
            form.identifier.save(update_fields=['barcode'])
        else:
            model = self.model.checkin_identifier.related.related_model
            model.objects.create(barcode=barcode, **{model.instance_attr: form.instance})


@admin.register(PersonIdentifier)
class PersonIdentifierAdmin(ModelAdmin):
    base_model = PersonIdentifier
    list_display = ('person', 'barcode')
    list_filter = ('person__adjudicator__institution', 'person__speaker__team__institution')
    search_fields = ('person__name', 'person__adjudicator__institution__name',
        'person__speaker__team__institution__name')


@admin.register(DebateIdentifier)
class DebateIdentifierAdmin(ModelAdmin):
    base_model = DebateIdentifier
    list_display = ('debate', 'barcode')
    list_filter = ('debate__round',)
    search_fields = ('debate__debateteam__team__short_name', 'debate__debateteam__team__long_name')


@admin.register(VenueIdentifier)
class VenueIdentifierAdmin(ModelAdmin):
    base_model = VenueIdentifier
    list_display = ('venue', 'barcode')
    list_filter = ('venue__venuecategory',)
    search_fields = ('venue__name', 'venue__venuecategory__name')


@admin.register(Event)
class CheckinEventAdmin(ModelAdmin):
    list_display = ('identifier', 'checkin_type', 'checkin_time')
    list_filter = ('identifier', 'identifier__polymorphic_ctype')

    @admin.display(description=_("Type"))
    def checkin_type(self, obj):
        klass = obj.identifier.polymorphic_ctype.model_class()
        return klass._meta.get_field(klass.instance_attr).remote_field.model._meta.verbose_name

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(None).prefetch_related('identifier__polymorphic_ctype')

    @admin.display(description=_("Checkin time"))
    def checkin_time(self, obj):
        return obj.time.strftime("%d %b %Y %H:%M:%S.%f")
