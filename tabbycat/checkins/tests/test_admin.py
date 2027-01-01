from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from checkins.models import Event, VenueIdentifier
from draw.models import Debate
from participants.models import Adjudicator, Coach, Speaker
from tournaments.models import Tournament
from venues.models import Venue


class BarcodeAdminTests(TestCase):
    def setUp(self):
        self.tournament = Tournament.objects.create(name="Open", slug="open")
        self.room = Venue.objects.create(name="Hall A", priority=1, tournament=self.tournament)
        self.request = RequestFactory().post('/')
        self.request.user = get_user_model()(is_superuser=True)
        self.admin = admin.site.get_model_admin(Venue)

    def submit(self, barcode, valid=True):
        self.room.refresh_from_db()
        form_class = self.admin.get_form(self.request, self.room)
        form = form_class({
            'name': self.room.name, 'priority': 1, 'tournament': self.tournament.pk,
            'barcode': barcode,
        }, instance=self.room)
        self.assertEqual(form.is_valid(), valid, form.errors)
        if valid:
            form.save(commit=False)
            self.admin.save_related(self.request, form, [], change=True)
        else:
            self.assertIn('barcode', form.errors)

    def test_barcode_on_general_form(self):
        for model in (Speaker, Adjudicator, Coach, Venue, Debate):
            with self.subTest(model=model):
                model_admin = admin.site.get_model_admin(model)
                self.assertIn('barcode', model_admin.get_fields(self.request))

    def test_barcode_initial_is_specific_to_room(self):
        VenueIdentifier.objects.create(venue=self.room, barcode='123456')
        other = Venue.objects.create(name="Hall B", priority=1, tournament=self.tournament)
        for room, expected in ((self.room, '123456'), (other, None)):
            form = self.admin.get_form(self.request, room)(instance=room)
            self.assertEqual(form['barcode'].value(), expected)

    def test_optional_barcode(self):
        self.submit('')
        self.assertFalse(VenueIdentifier.objects.exists())
        self.submit('012345')
        identifier = VenueIdentifier.objects.get()
        self.assertEqual(identifier.barcode, '012345')
        self.submit('123', valid=False)
        self.submit('654321')
        identifier.refresh_from_db()
        self.assertEqual(identifier.barcode, '654321')
        self.submit('')
        self.assertFalse(VenueIdentifier.objects.exists())

    def test_clearing_barcode_with_history_is_rejected(self):
        identifier = VenueIdentifier.objects.create(venue=self.room, barcode='123456')
        Event.objects.create(identifier=identifier, tournament=self.tournament)
        self.submit('', valid=False)
