import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest import mock

import pyzipper
from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve

from .api_views import validate_generate_params
from .forms import GenerateForm
from .validation import FIELDS, clean_value
from .views import generate_custom_client, get_full_url, _norm_hex_color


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

    def test_file_name_has_no_special_characters(self):
        github = mock.Mock(status_code=200)
        github.json.return_value = {'workflow_run_id': 1, 'html_url': ''}
        with mock.patch('rdgenerator.views.requests.post', return_value=github):
            for value in ('$(id)', "a'b`c`", 'a;b|c&d', '../../x'):
                with self.subTest(value=value):
                    cleaned, errors = validate_generate_params({'exename': value})
                    self.assertEqual(errors, {})
                    result = generate_custom_client(cleaned, 'https://rdgen.example.com')
                    self.assertRegex(result['filename'], r'\A[\w-]+\Z')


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


class CleanzipTests(TestCase):
    """cleanzip is reachable without auth: it deletes the inputs of the run whose uuid it is given,
    and only the runners of that run know the uuid."""

    setUp = GeneratorViewTests.setUp

    def _order(self):
        github = mock.Mock(status_code=200)
        github.json.return_value = {'workflow_run_id': 1, 'html_url': ''}
        with mock.patch('rdgenerator.views.requests.post', return_value=github) as post:
            result = generate_custom_client(validate_generate_params({'exename': 'client'})[0],
                                            'https://rdgen.example.com')
        inputs = post.call_args.kwargs['json']['inputs']
        # the log of the workflow is public and shows the inputs of the dispatch
        self.assertNotIn(result['uuid'], json.dumps(inputs))
        return result['uuid'], json.loads(inputs['zip_url'])['file']

    def _clean(self, value):
        return self.client.post('/cleanzip', data=json.dumps({'uuid': value}), content_type='application/json')

    def _zips(self):
        return set(os.listdir('temp_zips'))

    def test_runner_deletes_the_inputs_of_its_run_only(self):
        run, name = self._order()
        _, other = self._order()
        self.assertEqual(self.client.get('/get_zip', {'filename': name}).status_code, 200)
        # two jobs of the Windows workflow call it, the second one finds nothing
        for _ in range(2):
            self.assertEqual(self._clean(run).status_code, 200)
            self.assertEqual(self._zips(), {other})

    def test_nobody_else_deletes_anything(self):
        _, name = self._order()
        shown = name[len('secrets_'):-len('.zip')]
        for value in ('secrets_', 'secrets', '-', 'a', '.zip', name, shown, shown[:36], '', None, ['secrets_'],
                      '../temp_zips', '11111111-2222-3333-4444-555555555555'):
            with self.subTest(value=value):
                self._clean(value)
                self.assertEqual(self._zips(), {name})
        self.assertEqual(self._clean('secrets_').status_code, 403)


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


class BuildValueTests(SimpleTestCase):
    """The form and the API share one set of rules for what a build may be given."""

    base = ThemeColorValidationTests.base
    # the values are written into shell, sed, Rust, Dart, C++, TOML and RPM sources
    HOSTILE = ['$(id)', '`id`', "'; id; '", '" ; id ; "', 'a|id|e', 'a\\', 'a&b', 'a\nBASH_ENV=x', 'a\rb',
               'a\u2028b', 'a\x00b', 'a\x85b', 'a\nb', 'a;id', 'a<b', 'a>b', '%(id)', '%{lua:x}', '{a,b}', '${{ x }}',
               '-x', "https://x/$(id)", "https://x/'); id; ('", 'https://x/|e', 'https://x/&x',
               'https://x/\nX=1', 'https://x/%(id)', 'https://x/%{lua:x}', 'https://x/%lua', 'https://x/;id', '../../runs/1/cancel?']
    # no characters of their own: permanentPassword and sh_secret_field are never written into a source,
    # exename is reduced to letters, digits, _ and - before it is used
    FREE = {'exename', 'permanentPassword', 'sh_secret_field'}
    GOOD = {
        'exename': ['MS', 'My Client 2'],
        'appname': ['MS', 'My-Company', 'Zdalna pomoc (test)', 'Firma Żółć'],
        'compname': ['Purslane Ltd', 'ACME Sp. z o.o.', 'Lego A/S', 'R+D #1, Inc.'],
        'androidappid': ['com.carriez.flutter_hbb', 'pl.example.client2'],
        'serverIP': ['rustdesk.example.com', '192.0.2.1', 'example.com:21116', '[2001:db8::1]'],
        'serverPort': ['21116', '1', '65532'],
        'key': ['OeVuKk5nlHiXp+APNn0Y3pC1Iwpwn44JGqrQCsWqmBw='],
        'apiServer': ['https://rdgen.example.com', 'http://192.0.2.1:21114', 'example.com:21114', 'https://example.com/api/'],
        'urlLink': ['https://rustdesk.com', 'https://example.com/a-b_c/~d?x=1#top', 'http://example.com:8080'],
        'downloadLink': ['https://rustdesk.com/download', 'https://example.com/MS%20setup.exe'],
        'update_public_key': ['11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=', 'd75a980182b10ab7'],
        'app_version': ['1.5.3', '1.5.3+078', '1.5.4-1'],
        'permanentPassword': ['p$a"s\'s|&\\`w<ö>'],
        'sh_secret_field': ['s&cret'],
    }

    def _api(self, **values):
        return validate_generate_params({**self.base, **values})

    def _form(self, **values):
        return GenerateForm({**self.base, **values})

    def test_every_field_has_a_good_example(self):
        self.assertEqual(set(self.GOOD), set(FIELDS))

    def test_good_values_pass_unchanged(self):
        for field, values in self.GOOD.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    cleaned, errors = self._api(**{field: value})
                    self.assertEqual(errors, {})
                    self.assertEqual(cleaned[field], value)
                    if field in GenerateForm.base_fields:
                        form = self._form(**{field: value})
                        self.assertTrue(form.is_valid(), form.errors)
                        self.assertEqual(form.cleaned_data[field], value)

    def test_hostile_values_are_refused(self):
        for field in FIELDS:
            for value in self.HOSTILE:
                if field in self.FREE and value.isprintable():
                    continue
                with self.subTest(field=field, value=value):
                    self.assertIn(field, self._api(**{field: value})[1])
                    if field in GenerateForm.base_fields:
                        self.assertIn(field, self._form(**{field: value}).errors)

    def test_blank_means_the_default(self):
        for field in set(FIELDS) - {'exename'}:
            for value in ('', None):
                with self.subTest(field=field, value=value):
                    cleaned, errors = self._api(**{field: value})
                    self.assertEqual(errors, {})
                    self.assertEqual(cleaned[field], '')

    def test_newline_at_the_end_is_refused_by_the_api(self):
        for field, values in self.GOOD.items():
            with self.subTest(field=field):
                self.assertIn(field, self._api(**{field: values[0] + '\n'})[1])

    def test_too_long_values_are_refused(self):
        for field in FIELDS:
            with self.subTest(field=field):
                self.assertIn(field, self._api(**{field: self.GOOD[field][0] + 'a' * 600})[1])

    def test_only_strings_and_whole_numbers(self):
        for value in (['a'], {'a': 1}, True, 1.5):
            for field in FIELDS:
                with self.subTest(field=field, value=value):
                    self.assertIn(field, self._api(**{field: value})[1])
        self.assertEqual(self._api(serverPort=21116)[0]['serverPort'], '21116')

    def test_addresses_have_no_spaces(self):
        for field in ('serverIP', 'apiServer', 'urlLink', 'downloadLink'):
            with self.subTest(field=field):
                self.assertIn(field, self._api(**{field: 'https://example.com/a b'})[1])

    def test_port(self):
        self.assertEqual(clean_value('serverPort', ' 21116 '), '21116')
        # bash reads a leading zero as octal: 08080 stops the step that writes the server and the key
        for value in ('0', '65533', '99999', '21116/tcp', ':21116', '21116-21119', '-1', '٢١', '08080', '02111'):
            with self.subTest(value=value):
                self.assertIn('serverPort', self._api(serverPort=value)[1])


class WorkflowTests(SimpleTestCase):
    """GitHub pastes ${{ }} into a script before the shell reads it, so a value in it is code."""

    GITHUB = Path(__file__).resolve().parent.parent / '.github'
    # set by the owner of the repository or written in the workflow itself
    TRUSTED = re.compile(
        r'secrets\.(GENURL|SIGN_BASE_URL|SIGN_API_KEY|MACOS_P12_BASE64|MACOS_P12_PASSWORD)'
        r'|matrix\.job\.[\w-]+|github\.(repository|sha|workspace|token|event\.repository\.name)'
        r'|env\.(\w+_VERSION|RELEASE_NAME|project_path)'
        r'|inputs\.(configuration|platform|target_version)')

    def _files(self):
        return sorted(self.GITHUB.rglob('*.yml'))

    def _scripts(self, path):
        """(line number, text) of every script: run and the inputs of actions that are scripts."""
        lines = path.read_text(encoding='utf-8').split('\n')
        for i, line in enumerate(lines):
            m = re.match(r'( *(?:- )?)(?:run|command|script|scripts|setup|install): *(\S.*)$', line)
            if not m:
                continue
            body = [m.group(2)]
            for following in lines[i + 1:]:
                if following.strip() and len(following) - len(following.lstrip()) <= len(m.group(1)):
                    break
                body.append(following)
            yield i + 1, '\n'.join(body)

    def test_scripts_take_values_from_the_environment_only(self):
        found = 0
        for path in self._files():
            for number, text in self._scripts(path):
                found += 1
                for expression in re.findall(r'\$\{\{\s*(.*?)\s*\}\}', text):
                    with self.subTest(file=path.name, script=number, expression=expression):
                        self.assertRegex(expression, rf'\A(?:{self.TRUSTED.pattern})\Z')
        self.assertGreater(found, 200)

    def test_a_value_has_the_name_that_its_variable_says(self):
        for path in self._files():
            for name, expression in re.findall(r'^ +RDGEN_(\w+): \$\{\{ (.*?) \}\}$',
                                               path.read_text(encoding='utf-8'), re.M):
                with self.subTest(file=path.name, name=name):
                    self.assertEqual(name, expression.split('.')[1].upper())

    def _decrypt(self, secrets):
        text = (self.GITHUB / 'actions/decrypt-secrets/action.yml').read_text(encoding='utf-8')
        script = textwrap.dedent(text.split('run: |\n')[-1])
        with tempfile.TemporaryDirectory() as tmp:
            with pyzipper.AESZipFile(f'{tmp}/s.zip', 'w', encryption=pyzipper.WZ_AES) as zf:
                zf.setpassword(b"pa'ss")
                zf.writestr('secrets.json', json.dumps(secrets))
            env = {**os.environ, 'ZIP_PATH': f'{tmp}/s.zip', 'ZIP_PASSWORD': "pa'ss", 'GITHUB_ENV': f'{tmp}/env'}
            run = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True)
            written = Path(tmp, 'env').read_text(encoding='utf-8') if Path(tmp, 'env').exists() else ''
        return run, written

    def test_decrypt_writes_what_the_server_accepts(self):
        secrets = {field: value for field, values in BuildValueTests.GOOD.items()
                   if field not in BuildValueTests.FREE for value in values}
        secrets.update(custom='QUJD+/==', themeColor='#1A2B3C', iconlink_url='false', logolink_file='')
        run, written = self._decrypt(secrets)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(written, ''.join(f'{k}={v}\n' for k, v in secrets.items() if v))

    def test_decrypt_refuses_an_unsafe_value_and_writes_nothing(self):
        for value in ('a\nBASH_ENV=/x', 'a\rb', 'a\u2028b', '$(id)', '`id`', "a'b", 'a"b', 'a|e', 'a&b',
                      'a;id', 'a\\b', '%{lua:x}', '<(id)', ['a'], 1):
            with self.subTest(value=value):
                run, written = self._decrypt({'first': 'ok', 'urlLink': value})
                self.assertEqual(run.returncode, 1)
                self.assertEqual(written, '')
                self.assertIn("'urlLink'", run.stderr)
                if isinstance(value, str):
                    self.assertNotIn(value, run.stderr)
        self.assertEqual(self._decrypt({'A\nB': 'x'})[0].returncode, 1)
