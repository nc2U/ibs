import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_ibs/core/utils/url_utils.dart';

void main() {
  group('isAllowedExternalUri', () {
    test('allows http, https, mailto, and tel URIs', () {
      expect(isAllowedExternalUri(Uri.parse('https://ibs.dyibs.com/doc.pdf')), isTrue);
      expect(isAllowedExternalUri(Uri.parse('http://localhost:8000/test')), isTrue);
      expect(isAllowedExternalUri(Uri.parse('mailto:user@example.com')), isTrue);
      expect(isAllowedExternalUri(Uri.parse('tel:02-1234-5678')), isTrue);
    });

    test('blocks dangerous schemes and schemeless URIs', () {
      expect(isAllowedExternalUri(Uri.parse('javascript:alert(1)')), isFalse);
      expect(isAllowedExternalUri(Uri.parse('file:///etc/passwd')), isFalse);
      expect(isAllowedExternalUri(Uri.parse('intent://scan/#Intent;end')), isFalse);
      expect(isAllowedExternalUri(Uri.parse('data:text/html,<h1>x</h1>')), isFalse);
      expect(isAllowedExternalUri(Uri.parse('/relative/path')), isFalse);
      expect(isAllowedExternalUri(null), isFalse);
    });
  });
}
