from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TransactionTestCase

from checkins.consumers import CheckInEventConsumer
from checkins.models import Event, VenueIdentifier
from tournaments.models import Tournament
from venues.models import Venue


class CheckInConsumerTest(TransactionTestCase):
    def test_checkin_is_saved_once_and_sent_to_each_listener(self):
        tournament = Tournament.objects.create(slug='checkin-consumer-test')
        organizer = get_user_model().objects.create_superuser(username='organizer')
        venue = Venue.objects.create(tournament=tournament, name='Room', priority=1)
        identifier = VenueIdentifier.objects.create(venue=venue)

        async_to_sync(self.check_in_with_two_listeners)(tournament.slug, organizer, identifier.barcode)

        self.assertEqual(Event.objects.filter(tournament=tournament, identifier=identifier).count(), 1)

    async def check_in_with_two_listeners(self, slug, organizer, barcode):
        consumer = CheckInEventConsumer.as_asgi()
        sender = WebsocketCommunicator(consumer, f'/ws/{slug}/checkins/')
        listener = WebsocketCommunicator(consumer, f'/ws/{slug}/checkins/')
        for connection, user in ((sender, organizer), (listener, AnonymousUser())):
            connection.scope.update(user=user, url_route={'kwargs': {'tournament_slug': slug}})
            connected, _ = await connection.connect()
            self.assertTrue(connected)

        try:
            await sender.send_json_to({'status': True, 'type': 'venues', 'barcodes': [barcode], 'component_id': 1})
            sent = await sender.receive_json_from()
            received = await listener.receive_json_from()
            self.assertEqual(sent, received)
            self.assertTrue(received['created'])
            self.assertEqual(received['checkins'][0]['identifier'], barcode)
        finally:
            await listener.disconnect()
            await sender.disconnect()
