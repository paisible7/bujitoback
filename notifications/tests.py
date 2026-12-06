from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Notification

User = get_user_model()


class NotificationReadFilterTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='notif@example.com', password='Pass123!', role='client'
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        for i in range(30):
            Notification.objects.create(
                user=self.user,
                title=f'N{i}',
                message='m',
                is_read=i < 5,
            )

    def test_unread_filter_spans_all_pages(self):
        res = self.client.get('/api/notifications/?page=1&page_size=20&is_read=false')
        body = res.json()
        self.assertEqual(body['count'], 25)
        self.assertTrue(all(not n['is_read'] for n in body['results']))
        self.assertEqual(body['unread_count'], 25)

    def test_read_filter_keeps_global_unread_count(self):
        body = self.client.get('/api/notifications/?is_read=true&page=1').json()
        self.assertEqual(body['count'], 5)
        self.assertEqual(body['unread_count'], 25)

    def test_reading_decrements_and_read_all_clears(self):
        target = Notification.objects.filter(user=self.user, is_read=False).first()
        res = self.client.post(f'/api/notifications/{target.uuid}/read/')
        self.assertEqual(res.json()['unread_count'], 24)
        self.client.post('/api/notifications/read-all/')
        body = self.client.get('/api/notifications/?page=1').json()
        self.assertEqual(body['unread_count'], 0)
