from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image

from core.images import normalize_uploaded_image


def _upload(fmt, size=(40, 30), name='photo'):
    buf = BytesIO()
    Image.new('RGB', size, (200, 10, 10)).save(buf, format=fmt)
    ext = {'JPEG': 'jpg', 'TIFF': 'tif'}.get(fmt, fmt.lower())
    return SimpleUploadedFile(f'{name}.{ext}', buf.getvalue())


class NormalizeUploadedImageTests(SimpleTestCase):
    def test_web_format_is_kept(self):
        up = _upload('PNG')
        self.assertIs(normalize_uploaded_image(up), up)

    def test_non_web_format_becomes_jpeg(self):
        out = normalize_uploaded_image(_upload('TIFF', name='scan'))
        self.assertEqual(out.name, 'scan.jpg')
        self.assertEqual(Image.open(out).format, 'JPEG')

    def test_huge_image_is_downscaled(self):
        out = normalize_uploaded_image(_upload('JPEG', size=(4000, 3000)), max_side=1000)
        img = Image.open(out)
        self.assertEqual(max(img.size), 1000)

    def test_unreadable_file_returned_unchanged(self):
        up = SimpleUploadedFile('x.jpg', b'not an image')
        self.assertIs(normalize_uploaded_image(up), up)
