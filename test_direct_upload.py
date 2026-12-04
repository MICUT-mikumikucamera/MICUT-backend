"""Direct upload receipt, byte validation and duplicate-completion checks."""
import os
import unittest
from unittest.mock import patch

import test_worker as fixture
import files
import fake_ai
import store
import worker
from schemas import People


class DirectUploadTests(unittest.TestCase):
    setUp = fixture.WorkerTests.setUp

    def prepare(self):
        return self.client.post('/api/v1/jobs/uploads', headers={'X-Device-Id': 'upload-test'}, json={
            'capture': {'w': 40, 'h': 30, 'rotation': 0, 'fx': None,
                        'crop': {'x': 0, 'y': 0, 'width': 40, 'height': 30}},
            'extension': '.jpg', 'size': len(fixture.JPG)})

    def complete(self, receipt, owner='upload-test'):
        return self.client.post('/api/v1/jobs/uploads/complete',
                                headers={'X-Device-Id': owner}, json={'ticket': receipt['ticket']})

    def test_receipt_validation_and_idempotent_completion(self):
        with patch.dict(os.environ, SUPABASE_KEY='test-only-key'), \
                patch.object(files, 'SUPABASE_URL', 'https://storage.test'), \
                patch.object(files, 'sign_upload', return_value='https://storage.test/signed'), \
                patch.object(files, 'upload_size', return_value=len(fixture.JPG)), \
                patch('routers.jobs.dispatch') as dispatch:
            receipt = self.prepare().json()
            self.assertNotIn('test-only-key', str(receipt))
            self.assertEqual(self.complete(receipt, 'other-device').status_code, 422)
            self.assertEqual(self.complete({'ticket': receipt['ticket'] + 'x'}).status_code, 422)
            with patch('upload_ticket.time.time', return_value=10**12):
                self.assertEqual(self.complete(receipt).status_code, 422)
            first = self.complete(receipt)
            self.assertEqual(first.status_code, 201, first.text)
            second = self.complete(receipt)
            self.assertEqual(first.json()['job_id'], second.json()['job_id'])
            self.assertEqual(dispatch.call_count, 1)
            self.assertEqual(len(store.run('SELECT * FROM ai_tasks')), 1)
        job = store.get_job(first.json()['job_id'])
        files.save('uploads', job.photo.split('/')[-1], fixture.JPG)
        with patch.object(fake_ai, 'detect_people', return_value=People.model_validate(fake_ai.FAKE_PEOPLE)):
            self.assertTrue(worker.run_once())
        self.assertEqual(store.get_job(job.job_id).status, 'awaiting_person')

    def test_corrupt_image_rejected_before_inference(self):
        job = fixture.WorkerTests.create(self)
        files.save('uploads', 'test.jpg', b'not-an-image')
        with patch.object(fake_ai, 'detect_people') as detect:
            worker.run_once()
            detect.assert_not_called()
        self.assertEqual(store.get_job(job.job_id).error.code, 'UPLOAD_INVALID_FORMAT')

    def test_size_mismatch_and_closed_demo(self):
        with patch.dict(os.environ, SUPABASE_KEY='test-only-key'), \
                patch.object(files, 'SUPABASE_URL', 'https://storage.test'), \
                patch.object(files, 'sign_upload', return_value='https://storage.test/signed'), \
                patch.object(files, 'upload_size', return_value=len(fixture.JPG) + 1), \
                patch.object(files, 'delete') as delete:
            receipt = self.prepare().json()
            self.assertEqual(self.complete(receipt).status_code, 422)
            delete.assert_called_once()
            self.assertEqual(store.run('SELECT * FROM ai_tasks'), [])
            with patch.dict(os.environ, AI_EXECUTION_MODE='serverless', AI_DEMO_UNTIL=''):
                self.assertEqual(self.prepare().status_code, 503)
                self.assertEqual(self.complete(receipt).status_code, 503)

    def test_local_backend_requests_multipart(self):
        self.assertEqual(self.prepare().json(), {'supported': False})


if __name__ == '__main__':
    unittest.main()
