from ckanapi.cli.load import load_things, load_things_worker
from ckanapi.errors import NotFound, ValidationError, NotAuthorized
import json

import unittest
from io import BytesIO

class MockCKAN(object):
    def call_action(self, name, data_dict, requests_kwargs=None):
        if name == 'package_show' and data_dict['id'] == 'seekrit':
            raise NotAuthorized('naughty user')
        if name == 'package_create' and data_dict.get('name') == '34':
            raise ValidationError({'name': 'That URL is already in use.'})
        if name == 'organization_update':
            if data_dict['id'] == 'used' and data_dict.get('users') != [
                    'people']:
                raise ValidationError({'users': 'should be unchanged'})
            if data_dict['id'] == 'unused' and data_dict.get('users') != []:
                raise ValidationError({'users': 'should be cleared'})
        if name == 'resource_view_show' and data_dict['id'] == '123':
            raise NotFound('no resource view with ID 123')
        if name == 'datastore_search' and (data_dict['resource_id'] == '123' or data_dict['resource_id'] == '111'):
            raise NotFound('no resource datastore with ID 123')
        if name == 'datastore_create' and (data_dict['resource_id'] == '789' or data_dict['resource_id'] == '111'):
            raise ValidationError({'pg_error': 'no db connection'})
        try:
            return {
                'package_show': {
                    '12': {'title': "Twelve"},
                    '30ish': {'id': '34', 'title': "Thirty-four"},
                    '34': {'id': '34', 'title': "Thirty-four"},
                    '46': {'id': '46', 'name': '46', 'title': 'Forty-six'},
                    },
                'group_show': {
                    'ab': {'title': "ABBA"},
                    },
                'organization_show': {
                    'cd': {'id': 'cd', 'title': "Super Trouper"},
                    'used': {'users': ['people']},
                    'unused': {'users': ['people']},
                    },
                'package_create': {
                    None: {'id': 'some-generated-uuid', 'name': 'something-new'},
                    '46': {'id': '46', 'name': '46'},
                    },
                'package_update': {
                    '34': {'id': '34', 'name': 'something-updated'},
                    '46': {'id': '46', 'name': '46'},
                    },
                'resource_view_show': {
                    '456': {'description': 'Test view', 'package_id': '46', 'resource_id': '456'}
                },
                'resource_view_create': {
                    '123': {'description': 'Test view', 'package_id': '46', 'resource_id': '123'},
                },
                'resource_view_update': {
                    '456': {'description': 'Test view', 'package_id': '46', 'resource_id': '456'},
                },
                'datastore_search': {
                    '456': {'resource_id': '456', 'fields': [{'id': 'test_field1', 'type': 'text'}, {'id': 'test_field2', 'type': 'text'}]},
                    '789': {'resource_id': '789', 'fields': [{'id': 'test_field1', 'type': 'text'}, {'id': 'test_field2', 'type': 'text'}]},
                },
                'datastore_create': {
                    '123': {'resource_id': '123', 'fields': [{'id': 'test_field1', 'type': 'text'}, {'id': 'test_field2', 'type': 'text'}]},
                    '456': {'resource_id': '456', 'fields': [{'id': 'test_field1', 'type': 'text'}, {'id': 'test_field2', 'type': 'text'}]},
                },
                'group_update': {
                    'ab': {'id': 'ab', 'name': 'group-updated'},
                    },
                'organization_update': {
                    'cd': {'id': 'cd', 'name': 'org-updated'},
                    'used': {'id': 'used', 'name': 'users-unchanged'},
                    'unused': {'id': 'unused', 'name': 'users-cleared'},
                    },
                'organization_create': {
                    None: {'id': 'some-generated-uuid', 'name': 'org-created'},
                    },
                'user_show': {
                    'test_user': {'id': 'test_user', 'name': 'test_user'},
                },
                'user_create': {
                    None: {'id': 'some-generated-uuid', 'name': 'test_user'}
                },
                'api_token_create': {
                    'this-is-a-token': {
                        'id': 'this-is-a-token'
                    }
                },
                }[name][data_dict.get('id', data_dict.get('resource_id'))]
        except KeyError as e:
            raise NotFound()


class TestCLILoad(unittest.TestCase):
    def setUp(self):
        self.ckan = MockCKAN()
        self.stdout = BytesIO()
        self.stderr = BytesIO()

    def test_create_with_no_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "45","title":"Forty-five"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new'})

    def test_create_with_corrupted_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "45","title":"Forty-five","resources":[{"id":"123"}]}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new'})

    def test_create_with_complete_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(
                 b'{"name": "45","title":"Forty-five",'
                 b'"resources":[{"id":"123","url_type":"","url":"http://example.com"}]}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new'})

    def test_create_with_resource_views(self):
        """
        A dataset with Resources that have views should create
        the resource views.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '123',
                'url': 'http://example.com',
                'datastore_active': True,
                'resource_views': [{
                    'description': 'Test view',
                    'filterable': True,
                    'id': '123',
                    'resource_id': '123',
                    'responsive': True,
                    'show_fields': ['_id']
                }]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': True,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': True,
                '--datastore-fields': False,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new', 'created_resource_views': ['123']})

    def test_create_with_resource_datastore_fields(self):
        """
        A dataset with Resources that have datastore fields should create
        the datastore table with the fields.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '123',
                'url': 'http://example.com',
                'datastore_active': True,
                'datastore_fields': [
                    {'id': 'test_field1', 'type': 'text'},
                    {'id': 'test_field2', 'type': 'text'},
                ]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': True,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': True,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new', 'created_datastore_tables': ['123']})

    def test_create_with_bad_resource_datastore_fields(self):
        """
        A dataset with Resources that have datastore fields that exist
        but throw ValidationErrors should skip them.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '789',
                'url': 'http://example.com',
                'datastore_active': True,
                'datastore_fields': [
                    {'id': 'test_field1', 'type': 'text'},
                    {'id': 'test_field2', 'type': 'text'},
                ]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': True,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': True,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new', 'skipped_datastore_tables': ["789: {'pg_error': 'no db connection'}"]})

    def test_create_only(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': True,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "45","title":"Forty-five"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new'})

    def test_create_empty_dict(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'something-new'})

    def test_create_bad_option(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "45","title":"Forty-five"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'show')
        self.assertEqual(error, 'NotFound')
        self.assertEqual(data, [None, '45'])

    def test_update_with_no_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "30ish","title":"3.4 times ten"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '34', 'name': 'something-updated'})

    def test_update_with_corrupted_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "30ish","title":"3.4 times ten","resources":[{"id":"123"}]}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '34', 'name': 'something-updated'})

    def test_update_with_complete_resources(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(
                 b'{"name": "30ish","title":"3.4 times ten",'
                 b'"resources":[{"id":"123","url_type":"","url":"http://example.com"}]}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '34', 'name': 'something-updated'})

    def test_update_with_resource_views(self):
        """
        A dataset with Resources that have views should update
        the resource views.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '456',
                'url': 'http://example.com',
                'datastore_active': True,
                'resource_views': [{
                    'description': 'Test view',
                    'filterable': True,
                    'id': '456',
                    'resource_id': '456',
                    'responsive': True,
                    'show_fields': ['_id']
                }]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': True,
                '--datastore-fields': False,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '46', 'name': '46', 'updated_resource_views': ['456']})

    def test_update_with_new_resource_views(self):
        """
        A dataset with Resources that have NEW views should not
        be able to create the resource views, just skip them.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '456',
                'url': 'http://example.com',
                'datastore_active': True,
                'resource_views': [{
                    'description': 'Test view',
                    'filterable': True,
                    'id': '123',
                    'resource_id': '456',
                    'responsive': True,
                    'show_fields': ['_id']
                }]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': True,
                '--datastore-fields': False,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '46', 'name': '46', 'skipped_resource_views': ['123']})

    def test_update_with_resource_datastore_fields(self):
        """
        A dataset with Resources that have datastore fields should create
        the datastore table with the fields.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '456',
                'url': 'http://example.com',
                'datastore_active': True,
                'datastore_fields': [
                    {'id': 'test_field1', 'type': 'text'},
                    {'id': 'test_field2', 'type': 'text'},
                ]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': True,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '46', 'name': '46', 'created_datastore_tables': ['456']})

    def test_update_with_bad_resource_datastore_fields(self):
        """
        A dataset with Resources that have datastore fields that do not exist
        should throw ValidationErrors should raise the error as normal.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'id': '111',
                'url': 'http://example.com',
                'datastore_active': True,
                'datastore_fields': [
                    {'id': 'test_field1', 'type': 'text'},
                    {'id': 'test_field2', 'type': 'text'},
                ]
            }]
        }
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': True,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, 'ValidationError')
        self.assertEqual(data, {'pg_error': 'no db connection'})

    def test_update_with_resource_datastore_fields_no_resource_id(self):
        """
        A dataset with Resources that have datastore fields but no ID
        should raise a KeyError.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'url': 'http://example.com',
                'datastore_active': True,
                'datastore_fields': [
                    {'id': 'test_field1', 'type': 'text'},
                    {'id': 'test_field2', 'type': 'text'},
                ]
            }]
        }
        with self.assertRaises(KeyError) as ke:
            load_things_worker(self.ckan, 'datasets', {
                    '--create-only': False,
                    '--update-only': True,
                    '--upload-resources': False,
                    '--insecure': False,
                    '--resource-views': False,
                    '--datastore-fields': True,
                    },
                stdin=BytesIO(json.dumps(payload).encode()),
                stdout=self.stdout)
        self.assertEqual(str(ke.exception), "'id'")

    def test_update_with_resource_views_no_resource_id(self):
        """
        A dataset with Resources that have views but no ID
        should raise a KeyError.
        """
        payload = {
            'name': '46',
            'title': 'Forty-six',
            'resources': [{
                'name': 'resource1',
                'format': 'csv',
                'url': 'http://example.com',
                'datastore_active': True,
                'resource_views': [{
                    'description': 'Test view',
                    'filterable': True,
                    'id': '123',
                    'resource_id': '456',
                    'responsive': True,
                    'show_fields': ['_id']
                }]
            }]
        }
        with self.assertRaises(KeyError) as ke:
            load_things_worker(self.ckan, 'datasets', {
                    '--create-only': False,
                    '--update-only': True,
                    '--upload-resources': False,
                    '--insecure': False,
                    '--resource-views': True,
                    '--datastore-fields': False,
                    },
                stdin=BytesIO(json.dumps(payload).encode()),
                stdout=self.stdout)
        self.assertEqual(str(ke.exception), "'id'")

    def test_update_only(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': True,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "34","title":"3.4 times ten"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': '34', 'name': 'something-updated'})

    def test_update_bad_option(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': True,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "34","title":"3.4 times ten"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, 'ValidationError')
        self.assertEqual(data, {'name': 'That URL is already in use.'})

    def test_update_unauthorized(self):
        load_things_worker(self.ckan, 'datasets', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"name": "seekrit", "title": "Things"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'show')
        self.assertEqual(error, 'NotAuthorized')
        self.assertEqual(data, 'naughty user')

    def test_update_group(self):
        load_things_worker(self.ckan, 'groups', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"id": "ab","title":"a balloon"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'ab', 'name': 'group-updated'})

    def test_update_organization_two(self):
        load_things_worker(self.ckan, 'organizations', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(
                b'{"name": "cd", "title": "Go"}\n'
                b'{"name": "ef", "title": "Play"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response.count(b'\n'), 2, response)
        self.assertEqual(response[-1:], b'\n')
        r1, r2 = response.split(b'\n', 1)
        timstamp, action, error, data = json.loads(r1.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'cd', 'name': 'org-updated'})
        timstamp, action, error, data = json.loads(r2.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'org-created'})

    def test_update_organization_with_users_unchanged(self):
        load_things_worker(self.ckan, 'organizations', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"id": "used", "title": "here"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'used', 'name': 'users-unchanged'})

    def test_update_organization_with_users_cleared(self):
        load_things_worker(self.ckan, 'organizations', {
                '--create-only': False,
                '--update-only': False,
                '--upload-resources': False,
                '--insecure': False,
                '--resource-views': False,
                '--datastore-fields': False,
                },
            stdin=BytesIO(b'{"id": "unused", "users": []}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'unused', 'name': 'users-cleared'})

    def test_parent_load_two(self):
        load_things(self.ckan, 'datasets', {
                '--quiet': False,
                '--ckan-user': None,
                '--config': None,
                '--remote': None,
                '--apikey': None,
                '--worker': False,
                '--log': None,
                '--gzip': False,
                '--processes': '1',
                '--input': None,
                '--create-only': False,
                '--update-only': False,
                '--start-record': '1',
                '--max-records': None,
                '--upload-resources': False,
                '--upload-logo': False,
                '--insecure': False,
                '--api-tokens': False,
                '--resource-views': False,
                '--datastore-fields': False,
            },
            worker_pool=self._mock_worker_pool,
            stdin=BytesIO(
                b'{"name": "cd", "title": "Go"}\n'
                b'{"name": "ef", "title": "Play"}\n'
                ),
            stdout=self.stdout,
            stderr=self.stderr)
        self.assertEqual(self.worker_cmd, [
            'ckanapi', 'load', 'datasets', '--worker'])
        self.assertEqual(self.worker_processes, 1)
        self.assertEqual(self.worker_jobs, [
            (1, b'{"name": "cd", "title": "Go"}\n'),
            (2, b'{"name": "ef", "title": "Play"}\n'),
            ])

    def test_parent_load_start_max(self):
        load_things(self.ckan, 'groups', {
                '--quiet': False,
                '--ckan-user': None,
                '--config': None,
                '--remote': None,
                '--apikey': None,
                '--worker': False,
                '--log': None,
                '--gzip': False,
                '--processes': '1',
                '--input': None,
                '--create-only': False,
                '--update-only': False,
                '--start-record': '2',
                '--max-records': '2',
                '--upload-resources': False,
                '--upload-logo': False,
                '--insecure': False,
                '--api-tokens': False,
                '--resource-views': False,
                '--datastore-fields': False,
            },
            worker_pool=self._mock_worker_pool,
            stdin=BytesIO(
                b'{"name": "cd", "title": "Go"}\n'
                b'{"name": "ef", "title": "Play"}\n'
                b'{"name": "gh", "title": "Hotel"}\n'
                b'{"name": "ij", "title": "Ambient"}\n'
                ),
            stdout=self.stdout,
            stderr=self.stderr)
        self.assertEqual(self.worker_cmd, [
            'ckanapi', 'load', 'groups', '--worker'])
        self.assertEqual(self.worker_processes, 1)
        self.assertEqual(self.worker_jobs, [
            (2, b'{"name": "ef", "title": "Play"}\n'),
            (3, b'{"name": "gh", "title": "Hotel"}\n'),
            ])

    def test_parent_parallel_limit(self):
        self.ckan.parallel_limit = 2
        load_things(self.ckan, 'datasets', {
                '--quiet': False,
                '--ckan-user': None,
                '--config': None,
                '--remote': None,
                '--apikey': None,
                '--worker': False,
                '--log': None,
                '--gzip': False,
                '--processes': '5',
                '--input': None,
                '--create-only': False,
                '--update-only': False,
                '--start-record': '1',
                '--max-records': None,
                '--upload-resources': False,
                '--upload-logo': False,
                '--insecure': False,
                '--api-tokens': False,
                '--resource-views': False,
                '--datastore-fields': False,
            },
            worker_pool=self._mock_worker_pool,
            stdin=BytesIO(
                b'{"name": "cd", "title": "Go"}\n'
                b'{"name": "ef", "title": "Play"}\n'
                ),
            stdout=self.stdout,
            stderr=self.stderr)
        self.assertEqual(self.worker_cmd, [
            'ckanapi', 'load', 'datasets', '--worker'])
        self.assertEqual(self.worker_processes, 2)

    def test_create_user(self):
        load_things_worker(self.ckan, 'users', {
                '--create-only': True,
                '--update-only': False,
                '--insecure': False,
                '--api-tokens': False,
                },
            stdin=BytesIO(b'{"name":"test_user"}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'id': 'some-generated-uuid', 'name': 'test_user'})

    def test_create_user_with_api_token(self):
        load_things_worker(self.ckan, 'users', {
                '--create-only': True,
                '--update-only': False,
                '--insecure': False,
                '--api-tokens': True,
                },
            stdin=BytesIO(b'{"name":"test_user","api_token_list":[{"user_id":"test_user","id":"this-is-a-token","name":"this-is-a-token","created_at":null,"last_access":null}]}\n'),
            stdout=self.stdout)
        response = self.stdout.getvalue()
        self.assertEqual(response[-1:], b'\n')
        timstamp, action, error, data = json.loads(response.decode('UTF-8'))
        self.assertEqual(action, 'create')
        self.assertEqual(error, None)
        self.assertEqual(data, {'created_tokens': ['this-is-a-token'], 'id': 'some-generated-uuid', 'name': 'test_user'})

    def _mock_worker_pool(self, cmd, processes, job_iter):
        self.worker_cmd = cmd
        self.worker_processes = processes
        self.worker_jobs = list(job_iter)
        for i, j in self.worker_jobs:
            jname = json.loads(j.decode('UTF-8'))
            yield [[], i, json.dumps(['some-date', None, None, {'id':jname}]
                ).encode('UTF-8') + b'\n']


MIGRATION_ARGUMENTS = {
    '--quiet': False,
    '--ckan-user': None,
    '--config': None,
    '--remote': None,
    '--apikey': None,
    '--worker': False,
    '--log': None,
    '--gzip': False,
    '--processes': '1',
    '--input': None,
    '--create-only': False,
    '--update-only': False,
    '--start-record': '1',
    '--max-records': None,
    '--upload-resources': False,
    '--upload-logo': False,
    '--insecure': False,
    '--api-tokens': False,
    '--resource-views': True,
    '--datastore-fields': True,
    '--resource-id-map': None,
}


class MigrationCKAN(object):
    """
    A stateful local CKAN stand-in that assigns its own ids to new
    resources and answers Datastore/Resource View calls.
    """

    def __init__(self):
        self.datasets = {}
        self.datastore = {}
        self.views = {}
        self.calls = []
        self.next_id = 1000

    def new_id(self, prefix):
        self.next_id += 1
        return '%s-%s' % (prefix, self.next_id)

    def call_action(self, name, data_dict, requests_kwargs=None):
        self.calls.append((name, data_dict))
        if name == 'package_show':
            pkg = self.datasets.get(data_dict['id'])
            if not pkg:
                raise NotFound()
            return json.loads(json.dumps(pkg))
        if name == 'package_create':
            if data_dict.get('name') and data_dict['name'] in self.datasets:
                raise ValidationError({'name': 'already in use'})
            return self._save_package(data_dict)
        if name == 'package_update':
            if data_dict['id'] not in self.datasets and \
                    data_dict.get('name') not in self.datasets:
                raise NotFound()
            return self._save_package(data_dict)
        if name == 'datastore_create':
            rid = data_dict['resource_id']
            self.datastore[rid] = data_dict['fields']
            return {'resource_id': rid, 'fields': data_dict['fields']}
        if name == 'datastore_search':
            rid = data_dict['resource_id']
            if rid not in self.datastore:
                raise NotFound()
            return {'fields': self.datastore[rid]}
        if name == 'resource_view_show':
            view = self.views.get(data_dict['id'])
            if not view:
                raise NotFound()
            return view
        if name == 'resource_view_create':
            missing = [d for d in self._view_join_ids(data_dict)
                       if d not in self.datastore]
            if missing:
                raise ValidationError({'resource_id': 'no datastore'})
            vid = self.new_id('view')
            view = dict(data_dict, id=vid,
                        package_id=self._package_of(data_dict['resource_id']))
            self.views[vid] = view
            return view
        if name == 'resource_view_update':
            view = dict(data_dict)
            self.views[data_dict['id']] = view
            return view
        raise NotFound()

    def _view_join_ids(self, view):
        ids = []
        for container in ('view_config', 'config', 'options', 'settings'):
            cfg = view.get(container)
            if not isinstance(cfg, dict):
                continue
            join = cfg.get('join')
            joins = join if isinstance(join, list) else [join]
            for j in joins:
                if isinstance(j, dict):
                    rid = j.get('resource_id') or j.get('resource')
                    if rid:
                        ids.append(rid)
            rid = cfg.get('join_resource') or cfg.get('join_resource_id')
            if rid:
                ids.append(rid)
        return ids

    def _package_of(self, rid):
        for pkg in self.datasets.values():
            for res in pkg.get('resources', []):
                if res.get('id') == rid:
                    return pkg.get('id')
        return None

    def _save_package(self, data):
        pkg = dict(data)
        existing = self.datasets.get(pkg.get('id')) or \
            self.datasets.get(pkg.get('name')) or {}
        if existing:
            pkg['id'] = existing.get('id', pkg.get('id'))
        pkg['id'] = pkg.get('id') or self.new_id('pkg')
        returned = []
        for res in pkg.get('resources', []):
            if res.get('id') and res['id'] in self._known_resource_ids():
                returned.append(dict(res))
                continue
            new_res = dict(res)
            new_res['id'] = self.new_id('res')
            returned.append(new_res)
        pkg['resources'] = returned
        if existing:
            pkg['id'] = existing['id']
        self.datasets[pkg['id']] = pkg
        if pkg.get('name'):
            self.datasets[pkg['name']] = pkg
        return json.loads(json.dumps(pkg))

    def _known_resource_ids(self):
        ids = set()
        for pkg in self.datasets.values():
            for res in pkg.get('resources', []):
                ids.add(res.get('id'))
        return ids


class TestCLILoadMigration(unittest.TestCase):
    def setUp(self):
        self.ckan = MigrationCKAN()
        self.stdout = BytesIO()
        self.stderr = BytesIO()
        self.args = dict(MIGRATION_ARGUMENTS)

    def run_load(self, records, mapping):
        self.args['--resource-id-map'] = mapping
        load_things(self.ckan, 'datasets', self.args,
            stdin=BytesIO(b'\n'.join(json.dumps(r).encode() for r in records)),
            stdout=self.stdout, stderr=self.stderr)
        return [json.loads(line) for line in
                self.stdout.getvalue().splitlines() if line]

    def view(self, vid, own, join_resource, join_column):
        return {
            'id': vid,
            'title': vid,
            'view_type': 'data_explorer',
            'view_config': {
                'resource_id': own,
                'join': {'resource_id': join_resource,
                         'column': join_column},
            },
        }

    def test_cross_dataset_views_resolve_after_datastore(self):
        a = {
            'name': 'a',
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'datastore_fields': [
                    {'id': 'col_a', 'type': 'text'},
                    {'id': 'col_b', 'type': 'text'},
                ],
                'resource_views': [self.view('view-a', 'a-src',
                                             'b-src', 'col_b')],
            }],
        }
        b = {
            'name': 'b',
            'resources': [{
                'id': 'b-src', 'name': 'b.csv', 'format': 'csv',
                'url': 'http://example/b.csv',
                'datastore_fields': [
                    {'id': 'col_a', 'type': 'text'},
                    {'id': 'col_b', 'type': 'text'},
                ],
                'resource_views': [self.view('view-b', 'b-src', 'a-src', 'col_a')],
            }],
        }
        mapping = {'a-src': 'target-a', 'b-src': 'target-b'}
        results = self.run_load([a, b], mapping)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0][1], 'create')
        self.assertEqual(results[1][1], 'create')
        self.assertEqual(results[0][3]['created_resource_views'], ['view-a'])
        self.assertEqual(results[1][3]['created_resource_views'], ['view-b'])

        view_a = next(v for v in self.ckan.views.values()
                      if v['title'] == 'view-a')
        view_b = next(v for v in self.ckan.views.values()
                      if v['title'] == 'view-b')
        self.assertEqual(view_a['resource_id'], 'target-a')
        self.assertEqual(view_a['view_config']['resource_id'], 'target-a')
        self.assertEqual(view_a['view_config']['join']['resource_id'],
                         'target-b')
        self.assertEqual(view_b['view_config']['join']['resource_id'],
                         'target-a')

    def test_same_name_dataset_not_in_map_is_preserved(self):
        existing = {
            'id': 'existing-b',
            'name': 'b',
            'title': 'Pre-existing b',
            'resources': [{
                'id': 'legacy-dash', 'name': 'legacy.csv',
                'format': 'csv', 'url': 'http://example/legacy.csv',
                'resource_views': [{
                    'id': 'legacy-dash-view', 'title': 'dashboard',
                    'view_type': 'dashboard',
                }],
            }],
        }
        self.ckan.datasets['b'] = existing
        self.ckan.datasets['existing-b'] = existing
        self.ckan.datastore['legacy-dash'] = [{'id': 'x', 'type': 'text'}]

        source = {
            'name': 'a',
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'datastore_fields': [{'id': 'x', 'type': 'text'}],
                'resource_views': [self.view('view-a', 'a-src',
                                             'a-src', 'x')],
            }],
        }
        results = self.run_load([source], {'a-src': 'target-a'})

        self.assertEqual(results[0][1], 'create')
        self.assertEqual(self.ckan.datasets['b']['resources'][0]['id'],
                         'legacy-dash')
        self.assertEqual(
            [c[0] for c in self.ckan.calls].count('package_update'), 0)
        view = next(v for v in self.ckan.views.values()
                    if v['title'] == 'view-a')
        self.assertEqual(view['resource_id'], 'target-a')

    def test_missing_join_resource_and_column_report_both_sides(self):
        good = {
            'name': 'good',
            'resources': [{
                'id': 'good-src', 'name': 'good.csv', 'format': 'csv',
                'url': 'http://example/good.csv',
                'datastore_fields': [{'id': 'present', 'type': 'text'}],
                'resource_views': [self.view('view-good', 'good-src',
                                             'good-src', 'present')],
            }],
        }
        bad = {
            'name': 'bad',
            'resources': [{
                'id': 'bad-src', 'name': 'bad.csv', 'format': 'csv',
                'url': 'http://example/bad.csv',
                'resource_views': [
                    self.view('view-bad-resource', 'bad-src',
                              'absent-src', 'anything'),
                    self.view('view-bad-column', 'bad-src',
                              'good-src', 'absent_column'),
                ],
            }],
        }
        results = self.run_load([good, bad], {'good-src': 'target-good',
                                               'bad-src': 'target-bad'})
        self.assertEqual(results[0][3]['created_resource_views'],
                         ['view-good'])
        skipped = results[1][3]['skipped_resource_views']
        reasons = {s['reason']: s for s in skipped}
        self.assertEqual(set(reasons), {'missing_resource', 'missing_column'})
        self.assertEqual(reasons['missing_resource']['missing']['resource'],
                         'absent-src')
        self.assertEqual(reasons['missing_column']['missing']['column'],
                         'absent_column')
        self.assertIn('absent-src',
                      reasons['missing_resource']['message'])
        self.assertIn('absent_column',
                      reasons['missing_column']['message'])

    def test_mapped_existing_resource_is_recognised(self):
        self.ckan.datastore['kept-resource'] = [{'id': 'c', 'type': 'text'}]
        a = {
            'name': 'a',
            'resources': [{
                'id': 'old-resource', 'name': 'old.csv', 'format': 'csv',
                'url': 'http://example/old.csv',
                'resource_views': [self.view('view-a', 'old-resource',
                                             'old-resource', 'c')],
            }],
        }
        results = self.run_load([a], {'old-resource': 'kept-resource'})
        self.assertEqual(results[0][3]['created_resource_views'], ['view-a'])
        self.assertEqual(self.ckan.views['view-1003']['resource_id'],
                         'kept-resource')

    def test_record_level_mapping_is_used(self):
        a = {
            'name': 'a',
            'resource_id_map': {'a-src': 'target-a'},
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'resource_views': [self.view('view-a', 'a-src',
                                             'a-src', 'own_col')],
                'datastore_fields': [{'id': 'own_col', 'type': 'text'}],
            }],
        }
        results = self.run_load([a], {})
        self.assertEqual(results[0][3]['created_resource_views'], ['view-a'])

    def test_earlier_view_waits_for_later_dataset_datastore(self):
        # A is first in the input and its view reads B's resource b.  B's
        # Datastore fields only become queryable after B is loaded.
        a = {
            'name': 'a',
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'datastore_fields': [{'id': 'col_a', 'type': 'text'}],
                'resource_views': [self.view('view-a', 'a-src',
                                             'b-src', 'col_b')],
            }],
        }
        b = {
            'name': 'b',
            'resources': [{
                'id': 'b-src', 'name': 'shared.csv', 'format': 'csv',
                'url': 'http://example/shared.csv',
                'datastore_fields': [{'id': 'col_b', 'type': 'text'}],
            }, {
                'id': 'b-other', 'name': 'other.csv', 'format': 'csv',
                'url': 'http://example/other.csv',
                'datastore_fields': [{'id': 'col_c', 'type': 'text'}],
                'resource_views': [self.view('view-b', 'b-other',
                                             'a-src', 'col_a')],
            }],
        }
        results = self.run_load([a, b], {'a-src': 'target-a',
                                          'b-src': 'target-b',
                                          'b-other': 'target-b-other'})
        self.assertEqual(results[0][3]['created_resource_views'], ['view-a'])
        self.assertEqual(results[1][3]['created_resource_views'], ['view-b'])
        order = [c[0] for c in self.ckan.calls]
        a_view = order.index('resource_view_create')
        self.assertLess(order.index('package_create'), a_view)
        self.assertLess(order.index('datastore_create'), a_view)
        self.assertEqual(self.ckan.views['view-1006']['view_config']['join']
                         ['resource_id'], 'target-b')

    def test_legacy_worker_path_is_unchanged(self):
        payload = {
            'name': '46',
            'resources': [{
                'id': '456', 'name': 'resource1', 'format': 'csv',
                'url': 'http://example.com',
                'resource_views': [{
                    'description': 'Test view', 'filterable': True,
                    'id': '456', 'resource_id': '456',
                    'responsive': True, 'show_fields': ['_id'],
                }],
            }],
        }
        load_things_worker(MockCKAN(), 'datasets', {
                '--create-only': False, '--update-only': True,
                '--upload-resources': False, '--insecure': False,
                '--resource-views': True, '--datastore-fields': False,
                },
            stdin=BytesIO(json.dumps(payload).encode()),
            stdout=self.stdout)
        timestamp, action, error, data = json.loads(
            self.stdout.getvalue().decode())
        self.assertEqual(action, 'update')
        self.assertEqual(error, None)
        self.assertEqual(data['updated_resource_views'], ['456'])

    def test_unrelated_config_is_not_rewritten(self):
        a = {
            'name': 'a',
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'datastore_fields': [{'id': 'col_a', 'type': 'text'}],
                'resource_views': [{
                    'id': 'view-a', 'title': 'view-a',
                    'view_type': 'data_explorer',
                    'view_config': {
                        'resource_id': 'a-src',
                        'join': {'resource_id': 'a-src', 'column': 'col_a'},
                        'filters': [{'resource_id': 'a-src',
                                     'column': 'col_a'}],
                        'sort': 'col_a',
                    },
                }],
            }],
        }
        self.run_load([a], {'a-src': 'target-a'})
        stored = self.ckan.calls
        create = [c for c in stored if c[0] == 'resource_view_create'][0]
        config = create[1]['view_config']
        self.assertEqual(config['resource_id'], 'target-a')
        self.assertEqual(config['join']['resource_id'], 'target-a')
        self.assertEqual(config['filters'][0]['resource_id'], 'a-src')
        self.assertEqual(config['sort'], 'col_a')

    def test_retained_dashboard_survives_mapped_update(self):
        existing = {
            'id': 'pkg-b',
            'name': 'b',
            'title': 'Existing b',
            'resources': [{
                'id': 'dash-resource', 'name': 'dashboard.csv',
                'format': 'csv', 'url': 'http://example/dashboard.csv',
                'resource_views': [{
                    'id': 'dash-view', 'title': 'dashboard',
                    'view_type': 'dashboard',
                }],
            }, {
                'id': 'target-b', 'name': 'b.csv', 'format': 'csv',
                'url': 'http://example/b.csv',
            }],
        }
        self.ckan.datasets['b'] = existing
        self.ckan.datasets['pkg-b'] = existing
        self.ckan.datastore['dash-resource'] = [{'id': 'd', 'type': 'text'}]
        self.ckan.views['dash-view'] = existing['resources'][0][
            'resource_views'][0]

        a = {
            'name': 'a',
            'resources': [{
                'id': 'a-src', 'name': 'a.csv', 'format': 'csv',
                'url': 'http://example/a.csv',
                'datastore_fields': [{'id': 'col_a', 'type': 'text'}],
                'resource_views': [self.view('view-a', 'a-src',
                                             'b-src', 'col_b')],
            }],
        }
        b = {
            'name': 'b',
            'resources': [{
                'id': 'b-src', 'name': 'b.csv', 'format': 'csv',
                'url': 'http://example/b.csv',
                'datastore_fields': [{'id': 'col_b', 'type': 'text'}],
            }],
        }
        results = self.run_load([a, b], {'a-src': 'target-a',
                                          'b-src': 'target-b'})
        self.assertEqual(results[0][3]['created_resource_views'], ['view-a'])
        self.assertEqual(results[1][1], 'update')
        resources = self.ckan.datasets['b']['resources']
        self.assertEqual(sorted(r['id'] for r in resources),
                         ['dash-resource', 'target-b'])
        self.assertIn('dash-view', self.ckan.views)
        self.assertEqual(self.ckan.views['dash-view']['title'], 'dashboard')
