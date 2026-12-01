import unittest
from features.gpu_offload.gateway import needs_template_history


class TemplateRouteTests(unittest.TestCase):
    def test_route_exact_report_dimension(self):
        self.assertTrue(needs_template_history('/api/social-analytics/report?group_by=publish_template'))
        self.assertTrue(needs_template_history('/api/social-analytics/report?group_by=date%2Cpublish_template%2Cowner'))
        for target in [
            '/api/social-analytics/options',
            '/api/social-analytics/report?group_by=date,platform',
            '/api/social-analytics/report?search=publish_template',
            '/api/social-analytics/report?publish_template=facebook:3',
            '/api/social-analytics/export.csv?group_by=publish_template',
            '/api/socialkit-analytics/report?group_by=publish_template',
        ]:
            self.assertFalse(needs_template_history(target), target)


if __name__ == '__main__':
    unittest.main()
