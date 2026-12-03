"""Committed diffs, source precision, and immutable capabilities for web ratchets."""
import hashlib
import unittest
from test_stack_conformance import ROOT, sc

web = sc.web_ratchets
ROUTE = 'web/src/app/docs/llms.txt/route.ts'
CLIENT = 'web/src/components/checkout.tsx'
STATIC = "export const dynamic = 'force-static';\n"
HANDLER = "export function GET() { return new Response('body'); }\n"
META = 'https://graph.facebook.com/v24.0/123/events'
TIKTOK = 'https://business-api.tiktok.com/open_api/v1.3/event/track/'


def post(url):
    return f'fetch("{url}", {{ method: "POST" }});\n'


class WebRatchetsTest(unittest.TestCase):
    def cache(self, text):
        return list(web.static_cache(ROUTE, text, '', set(), sc.architecture))

    def events(self, text, path=CLIENT, previous='', added=()):
        return list(web.client_postbacks(path, text, previous, added, sc.architecture))

    def test_force_static_rejects_missing_or_unbounded_control(self):
        for extra in ('', 'const revalidate = 30;\n', 'export const revalidate = false;\n',
                      'export const revalidate = 31_536_000;\n', 'export const revalidate = Infinity;\n',
                      'export const revalidate = 600 * 60;\n', 'export const revalidate = 30 + delay;\n',
                      '// Cache-Control: no-store\n', 'const label = "Cache-Control";\n',
                      'const label = "headers: {\'Cache-Control\': \'no-store\'}";\n',
                      'const fake = { headers: { nested: { "Cache-Control": "no-store" } } };\n',
                      'const fake = { headers: { "Content-Type": "\'Cache-Control\': \'no-store\'" } };\n',
                      'const fake = { headers: { "X-Note": cond ? "Cache-Control" : "other" } };\n',
                      'const fake = { headers: { /* "Cache-Control": "no-store" */ "Content-Type": "text/plain" } };\n'):
            with self.subTest(extra=extra):
                rows = self.cache(STATIC + extra + HANDLER)
                self.assertEqual([(1, web.CACHE_RULE)], [(line, rule) for line, rule, _ in rows])

    def test_force_static_preserves_bounded_and_nonstatic_handlers(self):
        for text in (STATIC + 'export const revalidate = 0;\n' + HANDLER,
                     STATIC + 'export const revalidate = 1_800;\n' + HANDLER,
                     STATIC + '''export function GET() {
                       return Response.json({}, {headers: {'Content-Type': 'application/json', 'Cache-Control': 'no-store'}});
                     }\n''', STATIC + '''export function GET() {
                       return new Response('ok', {
                         headers: {
                           'Content-Type': 'text/plain; charset=utf-8',
                           // Short cache so fixes propagate.
                           'Cache-Control': PUBLIC_DOCUMENT_CACHE_CONTROL,
                         },
                       });
                     }\n''', STATIC + '''export function GET() {
                       const headers = new Headers({
                         'content-type': 'text/css; charset=utf-8',
                         'cache-control': PUBLIC_DOCUMENT_CACHE_CONTROL,
                       });
                       return new Response('', {headers});
                     }\n''', STATIC + '''export function GET() {
                       const response = new Response();
                       response.headers.set('cache-control', 'max-age=20');
                       return response;
                     }\n''', STATIC + '''export function GET() {
                       const headers = new Headers([['Cache-Control', 'no-store']]);
                       return new Response('', {headers});
                     }\n''', STATIC + '''export function GET() {
                       const headers = new Headers([
                         ['Content-Type', 'text/plain; charset=utf-8'],
                         ['Cache-Control', 'public, s-maxage=60'],
                       ]);
                       return new Response('', {headers});
                     }\n''', '/* ' + STATIC + ' */\n' + HANDLER,
                     'const dynamic = "force-static";\n' + HANDLER,
                     'export const dynamic = "force-dynamic";\n' + HANDLER,
                     'export const dynamic = "force-static" + suffix;\n' + HANDLER):
            with self.subTest(text=text):
                self.assertEqual([], self.cache(text))

    def test_both_vendor_transports_in_browser_scope(self):
        cases = (post(META), post(TIKTOK), f'window.fetch("{META}", {{"method": "POST"}});',
                 f'navigator.sendBeacon("{TIKTOK}", body);', f'axios.post("{TIKTOK}", payload);',
                 'fetch(\x60https://graph.facebook.com/v24.0/$' + '{pixelId}/events\x60, {\n method: "POST",\n});')
        for path in (CLIENT, 'apps/shop/src/ui.ts', 'web/src/app/checkout/button.tsx'):
            for call in cases:
                with self.subTest(path=path, call=call):
                    rows = self.events('"use client";\n' + call, path)
                    self.assertEqual([(2, web.CONVERSION_RULE)], [(line, rule) for line, rule, _ in rows])

    def test_no_browser_get_pixels_different_hosts_strings_or_unrelated_calls(self):
        for text in (f'fetch("{META}");', post(META).replace('POST', 'GET'),
                     post(META).replace('method:', 'body: { method: "POST" }, other:'),
                     post(META).replace('method:', 'note: "method: \'POST\'", other:'),
                     post(META).replace('POST"', 'POST" + suffix'),
                     post(META.replace('graph.facebook.com', 'graph.facebook.com.example.org')),
                     post(META.replace('/events', '/events-sandbox')), post('/api/checkout/conversion'),
                     f'client.fetch("{META}", {{method: "POST"}});',
                     f'const docs = "navigator.sendBeacon(\'{TIKTOK}\', body)";',
                     f'// navigator.sendBeacon("{TIKTOK}", body);',
                     'fbq("track", "PageView"); ttq.page();',
                     post('https://www.facebook.com/tr/?id=123')):
            with self.subTest(text=text):
                self.assertEqual([], self.events(text))

    def test_server_context_and_inherited_occurrences(self):
        self.assertEqual([], self.events('"use server";\n' + post(META)))
        self.assertEqual([], self.events('import "server-only";\n' + post(META)))
        self.assertEqual([], self.events(post(META), 'web/src/app/checkout/page.tsx'))
        self.assertEqual([], self.events('// unrelated\n' + post(META), previous=post(META), added={1}))
        self.assertEqual(2, self.events(post(META) * 2, previous=post(META), added={2})[0][0])
        for path in ('backend/src/provider.ts', 'web/src/backend/provider.ts', 'web/src/provider.server.ts',
                     'apps/api/src/provider.ts', 'web/src/app/webhook/route.ts', 'web/src/pages/api/capi.ts',
                     'apps/shop/server/src/provider.ts', 'services/marketing/src/provider.ts'):
            with self.subTest(path=path):
                self.assertFalse(web.browser_scope(path))

    def test_registry_binds_current_immutable_sources_and_does_not_allow_baselines(self):
        with sc.Tree(str(ROOT), 'HEAD') as tree:
            profile = sc.adoption.source_profile(tree)
            registry = sc.adoption.load_registry()
            self.assertEqual(profile, registry['profiles'][sc.adoption.profile_id(profile)])
            for path in ('web_ratchets.py', 'source_scope.py'):
                path = sc.adoption.PREFIX + path
                self.assertEqual(profile['sources'][path], hashlib.sha256(tree.read(path).encode()).hexdigest())
        self.assertTrue({web.CACHE_RULE, web.CONVERSION_RULE} <= set(profile['rules']))
        self.assertTrue({web.CACHE_RULE, web.CONVERSION_RULE}.isdisjoint(sc.adoption.current_rules()))
