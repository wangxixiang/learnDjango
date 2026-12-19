from importlib.util import find_spec
from unittest import skipUnless
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, override_settings

from hello.services.loading_photo_storage import (
    DOWNLOAD_URL_TTL_SECONDS,
    MAX_PHOTO_BYTES,
    UPLOAD_URL_TTL_SECONDS,
    LoadingPhotoStorage,
    LoadingPhotoStorageError,
    upload_headers,
)


class ProviderError(Exception):
    pass


class LoadingPhotoStorageTests(SimpleTestCase):
    key = "outbound-loading/15/af28be8f6e264265808b5945d908ae78.jpg"
    bucket = "wms-loading-photos"
    content_type = "image/jpeg"
    size = 12345

    def setUp(self):
        self.client_mock = Mock()
        self.storage = LoadingPhotoStorage(self.client_mock, self.bucket, (ProviderError,))

    def test_put_signs_type_size_and_nonoverwriting_condition(self):
        self.client_mock.generate_presigned_url.return_value = "https://example.test/temporary"
        self.assertEqual(
            self.storage.upload_url(self.key, self.content_type, self.size),
            "https://example.test/temporary",
        )
        self.assertEqual(upload_headers(self.content_type), {"Content-Type": self.content_type, "If-None-Match": "*"})
        self.client_mock.generate_presigned_url.assert_called_once_with(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": self.key,
                "ContentType": self.content_type,
                "ContentLength": self.size,
                "IfNoneMatch": "*",
            },
            ExpiresIn=UPLOAD_URL_TTL_SECONDS,
            HttpMethod="PUT",
        )

    def test_get_is_scoped_to_one_object(self):
        self.storage.download_url(self.key)
        self.client_mock.generate_presigned_url.assert_called_once_with(
            "get_object",
            Params={"Bucket": self.bucket, "Key": self.key},
            ExpiresIn=DOWNLOAD_URL_TTL_SECONDS,
            HttpMethod="GET",
        )

    def test_head_matches_exact_size_and_type(self):
        self.client_mock.head_object.return_value = {"ContentLength": self.size, "ContentType": self.content_type}
        self.assertIs(self.storage.verify_upload(self.key, self.content_type, self.size), True)
        self.client_mock.head_object.assert_called_once_with(Bucket=self.bucket, Key=self.key)
        for head_result in ({}, {"ContentLength": 0, "ContentType": self.content_type},
                            {"ContentLength": self.size, "ContentType": "image/png"}):
            self.client_mock.head_object.return_value = head_result
            with self.assertRaises(LoadingPhotoStorageError):
                self.storage.verify_upload(self.key, self.content_type, self.size)

    def test_rejects_nonimages_oversize_and_invalid_object_paths(self):
        for mime, size in (("image/svg+xml", 5), ("application/json", 100), ("image/jpeg", True),
                           ("image/png", 0), ("image/png", MAX_PHOTO_BYTES + 1)):
            with self.assertRaises(LoadingPhotoStorageError):
                self.storage.upload_url(self.key, mime, size)
        for key in ("outbound-loading/x/../private.jpg", "inbound-loading/photo.jpg", "outbound-loading/a.svg"):
            with self.assertRaises(LoadingPhotoStorageError):
                self.storage.download_url(key)
        self.client_mock.generate_presigned_url.assert_not_called()

    def test_provider_errors_are_redacted(self):
        self.client_mock.generate_presigned_url.side_effect = ProviderError("provider sensitive detail")
        self.client_mock.head_object.side_effect = ProviderError("provider sensitive detail")
        for callback in (
            lambda: self.storage.download_url(self.key),
            lambda: self.storage.upload_url(self.key, self.content_type, self.size),
            lambda: self.storage.verify_upload(self.key, self.content_type, self.size),
        ):
            with self.assertRaises(LoadingPhotoStorageError) as error:
                callback()
            self.assertNotIn("sensitive", str(error.exception))

    @override_settings(LOADING_PHOTO_R2_ACCOUNT_ID="")
    def test_missing_settings_fail_closed(self):
        with self.assertRaises(LoadingPhotoStorageError):
            LoadingPhotoStorage.from_settings()

    @skipUnless(find_spec("boto3"), "R2 SDK not installed")
    @override_settings(
        LOADING_PHOTO_R2_ACCOUNT_ID="a" * 32,
        LOADING_PHOTO_R2_BUCKET="wms-loading-photos",
        LOADING_PHOTO_R2_ACCESS_KEY_ID="unit-test-credential",
        LOADING_PHOTO_R2_SECRET_ACCESS_KEY="unit-test-secret",
        LOADING_PHOTO_R2_JURISDICTION="eu",
    )
    def test_sdk_generates_the_expected_headers_and_private_eu_endpoint_without_network(self):
        storage = LoadingPhotoStorage.from_settings()
        url = urlsplit(storage.upload_url(self.key, self.content_type, self.size))
        query = parse_qs(url.query)
        self.assertEqual(url.hostname, f"{'a' * 32}.eu.r2.cloudflarestorage.com")
        self.assertEqual(url.path, f"/{self.bucket}/{self.key}")
        self.assertEqual(query["X-Amz-Expires"], [str(UPLOAD_URL_TTL_SECONDS)])
        self.assertEqual(
            query["X-Amz-SignedHeaders"][0].split(";"),
            ["content-length", "content-type", "host", "if-none-match"],
        )
        download = urlsplit(storage.download_url(self.key))
        self.assertEqual(download.hostname, url.hostname)
        self.assertEqual(parse_qs(download.query)["X-Amz-Expires"], [str(DOWNLOAD_URL_TTL_SECONDS)])
