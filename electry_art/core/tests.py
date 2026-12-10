import logging
import sys
from types import SimpleNamespace
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import path

from electry_art.core.logging_filters import RequestErrorFormatter


SECRET_MARKER = 'ISSUE37_FAKE_SECRET_456'


def ok_view(request):
    return HttpResponse('OK')


def failing_view(request):
    raise RuntimeError(SECRET_MARKER)


def handler500(request):
    return HttpResponse('Server error', status=500)


# Only used by the test runner through override_settings.
urlpatterns = [
    path('issue37/ok/', ok_view, name='issue37_ok'),
    path('issue37/error/', failing_view, name='issue37_error'),
]


def issue37_not_found(request, exception):
    return HttpResponse("Not Found", status=404)


handler404 = issue37_not_found


@override_settings(ROOT_URLCONF=__name__, DEBUG=False, SECURE_SSL_REDIRECT=False)
class RequestLoggingIssue37Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username='issue37user', email='issue37@example.com',
            password='TestPassword37!',
        )

    def test_request_id_is_uuid4(self):
        response = self.client.get('/issue37/ok/')
        self.assertEqual(response.status_code, 200)
        rid = response['X-Request-ID']
        self.assertEqual(UUID(rid).version, 4)
        self.assertEqual(UUID(rid).hex, rid)
        self.assertEqual(response.wsgi_request.request_id, rid)

    def test_request_ids_differ(self):
        first = self.client.get('/issue37/ok/')
        second = self.client.get('/issue37/ok/')
        self.assertNotEqual(first['X-Request-ID'], second['X-Request-ID'])

    def test_external_request_id_is_ignored(self):
        response = self.client.get('/issue37/ok/', HTTP_X_REQUEST_ID='MY-FAKE-ID')
        self.assertNotEqual(response['X-Request-ID'], 'MY-FAKE-ID')
        self.assertEqual(UUID(response['X-Request-ID']).version, 4)

    def _csrf_denial(self, authenticated):
        client = Client(enforce_csrf_checks=True)
        if authenticated:
            client.force_login(self.user)
        with self.assertLogs('django.security', level='WARNING') as logs:
            response = client.post('/issue37/ok/')
        self.assertEqual(response.status_code, 403)
        records = [r for r in logs.records if r.getMessage().startswith('PERMISSION_DENIED ')]
        self.assertEqual(len(records), 1)
        message = records[0].getMessage()
        expected = self.user.pk if authenticated else None
        self.assertIn(f'user_id={expected} ', message)
        self.assertIn('method=POST ', message)
        self.assertIn('path=/issue37/ok/ ', message)
        self.assertIn('ip=127.0.0.1 ', message)
        self.assertIn(f"request_id={response['X-Request-ID']}", message)

    def test_authenticated_csrf_denial(self):
        self._csrf_denial(True)

    def test_guest_csrf_denial(self):
        self._csrf_denial(False)

    def test_suspicious_path_keeps_request_id(self):
        with self.assertLogs('django.security', level='WARNING') as logs:
            response = self.client.get('/.env')
        self.assertEqual(response.status_code, 404)
        messages = [r.getMessage() for r in logs.records if r.getMessage().startswith('SUSPICIOUS_PATH ')]
        self.assertEqual(len(messages), 1)
        self.assertIn(f"request_id={response['X-Request-ID']}", messages[0])

    def _server_error(self, authenticated):
        client = Client(raise_request_exception=False)
        if authenticated:
            client.force_login(self.user)
        with self.assertLogs('django.request', level='ERROR') as logs:
            response = client.get('/issue37/error/', {'secret': SECRET_MARKER})
        self.assertEqual(response.status_code, 500)
        records = [r for r in logs.records if getattr(r, 'status_code', None) == 500]
        self.assertEqual(len(records), 1)
        message = RequestErrorFormatter().format(records[0])
        expected = self.user.pk if authenticated else None
        for value in ('UNHANDLED_EXCEPTION', 'status=500', f'user_id={expected} ',
                      'method=GET', 'view=issue37_error', 'exception_type=RuntimeError',
                      f"request_id={response['X-Request-ID']}",
                      f'{__name__}.failing_view:'):
            self.assertIn(value, message)
        self.assertNotIn(SECRET_MARKER, message)
        return message

    def test_authenticated_exception(self):
        self._server_error(True)

    def test_guest_exception(self):
        self._server_error(False)

    def test_success_does_not_log_permission_denied(self):
        with self.assertNoLogs('django.security', level='WARNING'):
            response = self.client.get('/issue37/ok/')
        self.assertEqual(response.status_code, 200)


class RequestErrorFormatterIssue37Tests(SimpleTestCase):
    @staticmethod
    def make_record(request=None, exc_info=None, name='django.request'):
        record = logging.LogRecord(name, logging.ERROR, __file__, 1,
                                   'Original message %s', (SECRET_MARKER,), exc_info)
        record.request = request
        record.status_code = 500
        return record

    def test_missing_request_and_exception(self):
        message = RequestErrorFormatter().format(self.make_record())
        self.assertIn('HTTP_ERROR status=500', message)
        self.assertIn('request_id=None user_id=None method=None view=None exception_type=None', message)
        self.assertNotIn(SECRET_MARKER, message)

    def test_failed_user_lookup_does_not_break_logging(self):
        class BrokenUser:
            @property
            def pk(self):
                raise RuntimeError(SECRET_MARKER)

        request = SimpleNamespace(user=BrokenUser(), request_id='test-id', method='GET')
        message = RequestErrorFormatter().format(self.make_record(request))
        self.assertIn('request_id=test-id user_id=None', message)
        self.assertNotIn(SECRET_MARKER, message)

    def test_sensitive_data_and_cached_traceback_are_excluded(self):
        request = SimpleNamespace(user=SimpleNamespace(pk=13), request_id='test-id',
                                  method='POST', POST={'password': SECRET_MARKER},
                                  COOKIES={'session': SECRET_MARKER},
                                  META={'HTTP_AUTHORIZATION': SECRET_MARKER})
        try:
            raise RuntimeError(SECRET_MARKER)
        except RuntimeError:
            record = self.make_record(request, sys.exc_info())
        record.exc_text = SECRET_MARKER
        record.stack_info = SECRET_MARKER
        original = record.__dict__.copy()
        message = RequestErrorFormatter().format(record)
        self.assertIn('exception_type=RuntimeError', message)
        self.assertIn('test_sensitive_data_and_cached_traceback_are_excluded:', message)
        self.assertNotIn(SECRET_MARKER, message)
        self.assertEqual(record.__dict__, original)

    def test_non_request_logger_keeps_original_message(self):
        record = self.make_record(name='electryart.errors')
        self.assertIn(f'Original message {SECRET_MARKER}', RequestErrorFormatter().format(record))

    def test_configured_request_handlers_use_safe_formatter(self):
        logger = logging.getLogger('django.request')
        self.assertFalse(logger.propagate)
        self.assertTrue(logger.handlers)
        for handler in logger.handlers:
            self.assertIsInstance(handler.formatter, RequestErrorFormatter)

    def test_request_id_middleware_precedes_security_logging(self):
        middleware = list(settings.MIDDLEWARE)
        self.assertLess(middleware.index('electry_art.core.middleware.RequestIdMiddleware'),
                        middleware.index('electry_art.core.security_middleware.SecurityEventsMiddleware'))
        self.assertNotIn('electry_art.core.middleware.ErrorBoundaryMiddleware', middleware)
