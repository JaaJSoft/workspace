from django.test import SimpleTestCase

from workspace.mail.services.remote_images import has_remote_images


class HasRemoteImagesTests(SimpleTestCase):
    def test_a_remote_img_counts(self):
        self.assertTrue(
            has_remote_images('<p>Hi</p><img src="https://t.example/p.gif">')
        )

    def test_a_protocol_relative_img_counts(self):
        self.assertTrue(has_remote_images('<img src="//t.example/p.gif">'))

    def test_an_inline_data_img_does_not(self):
        self.assertFalse(has_remote_images('<img src="data:image/png;base64,AAAA">'))

    def test_a_css_background_counts(self):
        self.assertTrue(
            has_remote_images(
                "<td style=\"background: URL( 'https://t.example/bg.png' )\">x</td>"
            )
        )

    def test_an_image_set_counts(self):
        self.assertTrue(
            has_remote_images(
                '<div style="background-image: image-set(&quot;https://t.example/a.png&quot; 1x)"></div>'
            )
        )

    def test_a_css_data_url_does_not(self):
        self.assertFalse(
            has_remote_images(
                '<div style="background: url(data:image/png;base64,AA)"></div>'
            )
        )

    def test_text_mentioning_an_image_does_not(self):
        self.assertFalse(
            has_remote_images("<p>see url(https://x) and &lt;img src=x&gt;</p>")
        )

    def test_an_img_without_src_does_not(self):
        self.assertFalse(has_remote_images('<img alt="gone">'))

    def test_an_empty_body_does_not(self):
        self.assertFalse(has_remote_images(""))

    def test_a_css_escape_does_not_hide_an_image(self):
        self.assertTrue(
            has_remote_images(
                r'<p style="background: u\72l(https://t.example/a)">x</p>'
            )
        )

    def test_the_type_of_a_candidate_is_no_image(self):
        self.assertFalse(
            has_remote_images(
                "<p style='background: image-set("
                '"data:image/avif;base64,AA" type("image/avif"))'
                "'>x</p>"
            )
        )

    def test_a_style_that_cannot_be_read_counts(self):
        # Python converts no number of more than 4,300 digits.
        width = "1" * 5000
        self.assertTrue(
            has_remote_images(
                f'<p style="width:{width}px;background:url(https://t.example/a)">x</p>'
            )
        )

    def test_a_string_that_quotes_an_image_does_not(self):
        self.assertFalse(
            has_remote_images("<p style='content: \"url(https://t.example/a)\"'>x</p>")
        )
