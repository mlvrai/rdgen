import base64
import json
import os
import tempfile
from unittest import mock

import pyzipper
from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve

from .api_views import validate_generate_params
from .forms import GenerateForm
from .views import get_full_url, _norm_hex_color


class ThemeColorValidationTests(SimpleTestCase):
    base = {
        'platform': 'windows',
        'version': '1.5.3',
        'exename': 'client',
        'direction': 'both',
        'installation': 'installationY',
        'settings': 'settingsY',
        'theme': 'system',
        'themeDorO': 'default',
        'passApproveMode': 'password-click',
        'permissionsType': 'custom',
    }

    def _form(self, **overrides):
        data = dict(self.base)
        data.update(overrides)
        return GenerateForm(data)

    def test_theme_colors_accept_hash_or_bare_hex(self):
        form = self._form(themeColor='ff8800', themeSurfaceLight='#FFF6E9')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['themeColor'], '#FF8800')
        self.assertEqual(form.cleaned_data['themeSurfaceLight'], '#FFF6E9')

    def test_blank_theme_color_means_stock(self):
        form = self._form(themeColor='', themeSurfaceDark='   ')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['themeColor'], '')
        self.assertEqual(form.cleaned_data['themeSurfaceDark'], '')

    def test_bad_theme_color_is_rejected(self):
        for value in ('red', '#ff880', '#gg8800', '#ff8800ff'):
            with self.subTest(value=value):
                form = self._form(themeColor=value)
                self.assertFalse(form.is_valid())
                self.assertIn('themeColor', form.errors)

    def test_api_normalizes_theme_colors(self):
        data = dict(self.base)
        data.update({
            'themeColor': 'ff8800',
            'themeSurfaceLight': '#FFF6E9',
            'themeSurfaceDark': '',
            'themeMeColor': '#00AA66',
        })
        cleaned, errors = validate_generate_params(data)
        self.assertEqual(errors, {})
        self.assertEqual(cleaned['themeColor'], '#FF8800')
        self.assertEqual(cleaned['themeSurfaceLight'], '#FFF6E9')
        self.assertEqual(cleaned['themeSurfaceDark'], '')
        self.assertEqual(cleaned['themeMeColor'], '#00AA66')

    def test_api_rejects_bad_theme_color(self):
        data = dict(self.base)
        data['themeMeColor'] = 'green'
        _, errors = validate_generate_params(data)
        self.assertIn('themeMeColor', errors)

    def test_norm_hex_color(self):
        self.assertEqual(_norm_hex_color('ff8800'), '#FF8800')
        self.assertEqual(_norm_hex_color('#ff8800'), '#FF8800')
        self.assertEqual(_norm_hex_color(''), '')
        self.assertEqual(_norm_hex_color('nope'), '')


class GetFullUrlTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get('/', HTTP_HOST='127.0.0.1:8000')

    @override_settings(GENURL='', PROTOCOL='https')
    def test_uses_request_host_without_genurl(self):
        self.assertEqual(get_full_url(self.request), 'https://127.0.0.1:8000')

    @override_settings(GENURL='https://rdgen.example.com:4433/', PROTOCOL='https')
    def test_uses_genurl(self):
        self.assertEqual(get_full_url(self.request), 'https://rdgen.example.com:4433')

    @override_settings(GENURL='rdgen.example.com:8000', PROTOCOL='http')
    def test_adds_protocol_to_genurl_without_one(self):
        self.assertEqual(get_full_url(self.request), 'http://rdgen.example.com:8000')


@override_settings(GENURL='https://rdgen.example.com', PROTOCOL='https')
class GeneratorViewTests(TestCase):
    def setUp(self):
        cwd = os.getcwd()
        tmp = tempfile.TemporaryDirectory()
        os.chdir(tmp.name)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, cwd)

    def test_workflow_downloads_zip_from_genurl(self):
        github = mock.Mock(status_code=200)
        github.json.return_value = {'workflow_run_id': 1, 'html_url': ''}
        with mock.patch('rdgenerator.views.requests.post', return_value=github) as post:
            self.client.post('/generator', {
                'platform': 'windows',
                'version': '1.5.3',
                'exename': 'client',
                'direction': 'both',
                'installation': 'installationY',
                'settings': 'settingsY',
                'theme': 'system',
                'themeDorO': 'default',
                'passApproveMode': 'password-click',
                'permissionsType': 'custom',
            }, HTTP_HOST='127.0.0.1')

        post.assert_called_once()
        zip_url = json.loads(post.call_args.kwargs['json']['inputs']['zip_url'])
        self.assertEqual(zip_url['url'], 'https://rdgen.example.com')

        # The generated custom_.txt must hide RustDesk's "Powered by" link
        # through the built-in option, not by rewriting the translation.
        zip_path = os.path.join('temp_zips', zip_url['file'])
        with pyzipper.AESZipFile(zip_path) as zf:
            zf.setpassword(settings.ZIP_PASSWORD.encode())
            secrets = json.loads(zf.read('secrets.json'))
        custom = json.loads(base64.b64decode(secrets['custom']))
        self.assertEqual(custom['override-settings']['hide-powered-by-me'], 'Y')


class RunnerEndpointHardeningTests(TestCase):
    """save_custom_client and updategh are reachable without auth; they must
    only act on runs this server started."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def _upload(self, run_uuid):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return self.client.post('/save_custom_client', {
            'uuid': run_uuid,
            'file': SimpleUploadedFile('client.exe', b'MZ'),
        })

    def test_upload_for_unknown_run_is_rejected(self):
        resp = self._upload('11111111-2222-3333-4444-555555555555')
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(os.path.exists('exe'))

    def test_upload_for_known_run_is_saved(self):
        from .models import GithubRun
        run_uuid = '11111111-2222-3333-4444-555555555555'
        GithubRun.objects.create(uuid=run_uuid, status='in_progress')
        resp = self._upload(run_uuid)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(os.path.isfile(os.path.join('exe', run_uuid, 'client.exe')))

    def test_status_update_rejects_bad_uuid(self):
        resp = self.client.post('/updategh', data=json.dumps({'uuid': '../x', 'status': 'ok'}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)


class RouteTests(SimpleTestCase):
    """The proxy in front of this app lets only the runner endpoints through.
    A route that matches more than its exact path walks around that list:
    "/generator/../get_zip" is "/get_zip" for the proxy."""

    ROUTES = ['', 'generator', 'check_for_file', 'download', 'updategh', 'get_png',
              'save_custom_client', 'get_zip', 'cleanzip', 'api/generate', 'api/status']

    def test_exact_paths_resolve(self):
        for route in self.ROUTES:
            with self.subTest(route=route):
                resolve('/' + route)

    def test_only_the_exact_path_resolves(self):
        for route in self.ROUTES[1:]:
            for path in (f'/{route}/', f'//{route}', f'/{route}//', f'/{route}x', f'/{route}\n',
                         f'/{route}\r\n', f'/{route};x', f'/{route}/../get_zip', f'/{route}/./',
                         f'/get_zip/../{route}', f'/x/{route}', f'/./{route}', f'/ {route}'):
                with self.subTest(path=path):
                    self.assertRaises(Resolver404, resolve, path)
        for path in ('//', '/\n', '/../'):
            with self.subTest(path=path):
                self.assertRaises(Resolver404, resolve, path)

    def test_known_bypasses_get_404(self):
        for path in ('/generator/../get_zip', '/generator/.%2e/get_zip', '/generator/..%2Fget_zip',
                     '/generator/%2e%2e/get_zip', '/generator/%2E%2E%2fget_zip', '/generator//../get_zip',
                     '/generator%0A', '/generator%0a/../get_zip', '/check_for_file/..%2Fget_zip',
                     '/download/../get_png', '/startgh/../updategh', '/creategh/../updategh',
                     '/startgh', '/creategh', '/get_zip%0A', '/updategh/', '/api/generate%0A',
                     '/api/../generator'):
            for method in ('get', 'post'):
                with self.subTest(path=path, method=method):
                    resp = getattr(self.client, method)(path, HTTP_HOST='127.0.0.1')
                    self.assertEqual(resp.status_code, 404)


class LocalOnlyTests(TestCase):
    """The generator pages and the API answer only to a request made on the server itself."""

    LOCAL = ['/', '/generator', '/check_for_file', '/download', '/api/generate', '/api/status']
    RUNNER = ['/updategh', '/get_png', '/save_custom_client', '/get_zip', '/cleanzip']

    def _found(self, path, **headers):
        self.client.raise_request_exception = False
        resp = self.client.get(path, **headers)
        # a missing parameter is an error of the view, so the view was reached
        return resp.status_code != 404

    def test_local_request_reaches_the_view(self):
        for host in ('127.0.0.1:3150', 'localhost:8080', '[::1]:3150', '127.0.0.1'):
            for path in ('/', '/generator', '/download', '/api/generate', '/api/status'):
                with self.subTest(path=path, host=host):
                    self.assertTrue(self._found(path, HTTP_HOST=host))

    def test_request_through_the_proxy_gets_404(self):
        for path in self.LOCAL:
            for headers in ({'HTTP_HOST': 'rdgen.example.com'},
                            {'HTTP_HOST': 'rdgen:3150'},
                            {'HTTP_HOST': '127.0.0.1.example.com'},
                            {'HTTP_HOST': '127.0.0.1', 'HTTP_X_FORWARDED_FOR': '127.0.0.1'},
                            {'HTTP_HOST': '127.0.0.1', 'HTTP_X_FORWARDED_FOR': ''},
                            {'HTTP_HOST': 'localhost', 'HTTP_X_REAL_IP': '192.0.2.1'}):
                with self.subTest(path=path, headers=headers):
                    self.assertFalse(self._found(path, **headers))

    def test_runner_endpoints_work_through_the_proxy(self):
        for path in self.RUNNER:
            with self.subTest(path=path):
                self.assertTrue(self._found(path, HTTP_HOST='rdgen.example.com',
                                            HTTP_X_FORWARDED_FOR='192.0.2.1'))
