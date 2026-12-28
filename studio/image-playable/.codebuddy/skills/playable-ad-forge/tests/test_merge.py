"""Regression scenarios for the merged skill, with no live services or licensed assets."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))
spec = importlib.util.spec_from_file_location('play_intake', SKILL / 'scripts/play_intake.py')
intake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(intake)
URL = 'https://play.google.com/store/apps/details?id=com.example.test'


class MergeTest(unittest.TestCase):
    def test_host_staged_listing_and_youtube(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(intake, 'fetch', side_effect=AssertionError('host intake must not use HTTP')):
            root = Path(tmp)
            out = root / 'intake'
            listing = root / 'listing.html'
            listing.write_text('<title>Demo Quest</title><meta name="description" content="Tap gems"><img alt="Screenshot image" src="https://play-lh.googleusercontent.com/shot">')
            def host(**options):
                return intake.run_host(URL, out, **options)
            self.assertEqual(host(plan_only=True)['listing']['filename'], 'play-listing.html')
            plan = host(plan_only=True, listing_html=listing, youtube_name='Demo Quest')
            search = plan['search_requests'][0]
            (root / search['filename']).write_text('var ytInitialData = ' + json.dumps({'contents': [{'videoRenderer': {
                'videoId': 'abcdefghijk', 'title': {'runs': [{'text': 'Demo Quest Gameplay'}]},
                'lengthText': {'simpleText': '2:00'}, 'ownerText': {'simpleText': 'Studio'},
            }}]}))
            plan = host(plan_only=True, listing_html=listing, media_dir=root, youtube_name='Demo Quest')
            self.assertEqual(plan['query_used'], search['query'])
            self.assertEqual(plan['downloads'][0]['filename'], 'shot-00.bin')
            for group in plan['image_requests']:
                self.assertLessEqual(len(group['download_options']), 3)
                image = io.BytesIO()
                Image.new('RGB', (8, 8)).save(image, format='PNG')
                (root / group['download_options'][0]['filename']).write_bytes(image.getvalue())
            data = host(listing_html=listing, media_dir=root, youtube_name='Demo Quest')
            self.assertEqual(data['status'], 'text_only')
            self.assertFalse(data['youtube']['video_downloaded'])
            self.assertEqual(data['youtube']['preview_frame_count'], 3)
            self.assertTrue(all(len(item['sha256']) == 64 for item in data['files']))
            self.assertTrue((out / 'store.json').is_file())
            with self.assertRaises(intake.IntakeError):
                host(listing_html=listing, media_dir=root)

    def test_long_contact_sheet_covers_end(self):
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / 'clip.mp4'
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-v', 'error', '-f', 'lavfi', '-i',
                            'color=c=red:s=64x64:r=10:d=18', '-pix_fmt', 'yuv420p', str(clip)], check=True, timeout=30)
            result = subprocess.check_output([sys.executable, str(SKILL / 'scripts/frames.py'), tmp,
                                              '--video', str(clip), '--times', '17.8'], text=True, timeout=30)
            report = json.loads(result)
            self.assertEqual(report['contact_frames'], 48)
            self.assertGreater(report['contact_times_s'][-1], 17)
            self.assertTrue(Path(report['key_frames'][0]).is_file())

    def test_packaged_reconstruction_qa(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'runtime').mkdir()
            (root / 'src').mkdir()
            (root / 'assets/web').mkdir(parents=True)
            shutil.copyfile(SKILL / 'assets/runtime/runtime.js', root / 'runtime/runtime.js')
            fixture = bytes.fromhex('524946462800000057415645666d74201000000001000100401f0000803e00000200100064617461040000000100ff7f')
            import base64
            wave = 'data:audio/wav;base64,' + base64.b64encode(fixture).decode()
            bg = 'data:image/svg+xml;base64,' + base64.b64encode(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="#345"/></svg>'
            ).decode()
            cfg = {'reconstruction': True, 'reconstructionContract': 2, 'guideKind': 'none',
                   'designAspect': 16/9, 'downloadCard': {'name': 'Demo Quest', 'icon': 'bg', 'copyKey': 'pitch'},
                   'i18n': {'en': {'pitch': 'Match gems'}, 'es': {'pitch': 'Combina gemas'},
                            'pt': {'pitch': 'Combine gemas'}, 'zh': {'pitch': '配对宝石'}},
                   'background': 'bg', 'images': {'bg': bg}, 'music': 'music',
                   'sounds': {'music': wave, 'scene': wave, 'pop': wave},
                   'store': {'android': 'https://example.invalid/game'}}
            (root / 'src/index.src.html').write_text('<!doctype html><head>'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<style>body{margin:0}canvas{display:block;touch-action:none}</style>'
                '<!-- network:head --></head><body>'
                '<canvas id="c"></canvas><script>window.GAME_CFG=' + json.dumps(cfg) + ';</script>'
                '<!-- include: runtime/runtime.js --><!-- include: src/game.js --></body>')
            (root / 'src/game.js').write_text('''let score = 0;
                PA.boot(GAME_CFG, {init() {PA.session.reset(() => {
                  PA.emit('result', {result:'win'}); PA.emit('endcard');
                });}, update() {
                  if (!PA.input.touched && PA.realTime > 10 && !PA.session.ended) PA.session.trigger('idle');
                }, draw() {},
                acceptsPointer(x, y) { return !PA.session.ended && Math.abs(x-300) < 35 && Math.abs(y-300) < 35; },
                onDown() { if (PA.session.ended) return;
                  if (!PA.session.active) { PA.session.start(); PA.audio.setMusic('scene'); }
                  PA.audio.play('pop'); PA.emit('matched', {score: ++score});
                  if (score === 2) PA.session.win(); },
                qa() { return {progress:score, point:PA.toClient(300,300), playTarget:PA.toClient(300,300)}; }});''')
            (root / 'qa_bot.py').write_text('''ACTIVE_EXPECT = {"event": "matched", "data": {"score": 2}}
def active(snap, t):
    if t > 1 and snap["progress"] < 2:
        return {"click": (snap["point"]["x"], snap["point"]["y"])}
''')
            subprocess.run([sys.executable, str(SKILL/'scripts/build.py'), tmp, '--networks', 'google,web'],
                           check=True, capture_output=True, timeout=30)
            qa = [sys.executable, str(SKILL/'scripts/qa.py'), tmp, '--require-reconstruction', '--speed', '6',
                  '--timeout', '20', '--only', 'hook,active,idle,controls,cta,shots']
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
            result = subprocess.run(qa, env=env, capture_output=True, text=True, timeout=75)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root/'qa/report_active+controls+cta+hook+idle+shots.json').read_text())
            for key in ('cta_web_same_store_same_page', 'active_terminal_store_same_page',
                        'recording_responsive_layout_present', 'package_ok_google',
                        'reconstruction_music_starts'):
                self.assertTrue(report['checks'][key], key)
            events = report['runs']['active']['events']
            self.assertTrue(any(e['name'] == 'music_start' and e['data']['name'] == 'scene' for e in events))
            self.assertTrue(any(e['name'] == 'audio_play' and e['data']['name'] == 'pop' for e in events))
            google = next((root/'dist/google').glob('*.zip'))
            files = [root/'dist/web/index.html', root/'dist/google/index.html', google]
            self.assertEqual(report['artifacts_sha256'],
                             {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files})
            with zipfile.ZipFile(google) as archive:
                self.assertEqual(archive.namelist(), ['index.html'])
            with (root/'dist/google/index.html').open('a') as file:
                file.write('<!-- changed after packaging -->')
            result = subprocess.run([sys.executable, str(SKILL/'scripts/qa.py'), tmp, '--only', 'active',
                                     '--speed', '6', '--targets', 'google'],
                                    env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('FAIL package_ok_google', result.stdout)

    def test_first_tap_guard_applies_to_automatic_cta(self):
        from playwright.sync_api import sync_playwright
        runtime = (SKILL / 'assets/runtime/runtime.js').read_text()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for net, targets, held, calls in [
                ('applovin', ['applovin'], True, []),
                ('google', [], False, []),
                ('google', None, False, ['ExitApi.exit']),
            ]:
                page = browser.new_page()
                page.set_content(f'<canvas id="c"></canvas><script>window.NETWORK={json.dumps(net)};</script>')
                page.add_script_tag(content=runtime)
                page.evaluate('''targets => {
                    window.opens = []; window.open = (...args) => opens.push(args);
                    window.ExitApi = {exit: () => opens.push('ExitApi.exit')};
                    const cfg = {mute:false, store:{android:'https://example.invalid/game'}};
                    if (targets !== null) cfg.autoRedirectNetworks = targets;
                    PA.boot(cfg, {
                        init() {PA.session.reset(() => PA.emit('endcard'));}, draw() {}, update() {},
                        onDown() {PA.session.start(); PA.session.win();},
                    });
                }''', targets)
                page.wait_for_function('PA.realTime > 0')
                point = page.evaluate('PA.toClient(PA.view.w / 2, PA.view.h / 2)')
                page.mouse.click(point['x'], point['y'])
                self.assertEqual(page.evaluate('opens'), calls, net)
                self.assertEqual(page.evaluate("PA.events.some(e => e.name === 'ctaHeld')"), held, net)
                self.assertTrue(page.evaluate("PA.events.some(e => e.name === 'endcard')"), net)
                page.close()
            browser.close()

    def test_reconstruction_is_opt_in(self):
        from playwright.sync_api import sync_playwright
        runtime = (SKILL / 'assets/runtime/runtime.js').read_text()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for strict in (False, True):
                page = browser.new_page(viewport={'width': 390, 'height': 844}, has_touch=True)
                cfg = {'reconstruction': strict, 'mute': 'bl', 'store': {'android': 'https://example.invalid/game'}}
                page.set_content('<canvas id="c"></canvas>')
                page.add_script_tag(content=runtime)
                page.evaluate('''cfg => {
                    window.opens = []; window.open = (...args) => opens.push(args);
                    window.drops = 0; window.cancels = 0;
                    PA.boot(cfg, { init() { PA.session.reset(() => PA.emit('endcard')); },
                      draw() {}, update() {}, onDown() { PA.session.start(); },
                      onUp() { drops++; }, onCancel() { cancels++; } });
                }''', cfg)
                page.wait_for_function('Boolean(window.__qa && PA.realTime > 0)')
                self.assertIs(page.evaluate('!!PA.layout'), strict)
                self.assertFalse(page.evaluate('!!PA.muteRect'))
                if strict:
                    page.set_viewport_size({'width': 844, 'height': 390})
                    page.wait_for_function('PA.view.W === 844')
                    self.assertTrue(page.evaluate('''() => {const {game:g,card:c}=PA.layout;
                      return g.x+g.w<=c.x||g.y+g.h<=c.y;}'''))
                    point = page.evaluate('PA.toClient(200,200)')
                    page.dispatch_event('#c', 'pointerdown', {'clientX': point['x'], 'clientY': point['y'], 'pointerId': 7})
                    page.dispatch_event('#c', 'pointercancel', {'pointerId': 7})
                    self.assertEqual(page.evaluate('[drops,cancels]'), [0, 1])
                else:
                    page.mouse.click(160, 200)
                page.evaluate('PA.session.win()')
                self.assertEqual(page.evaluate('opens'), [['https://example.invalid/game', '_self']])
                page.close()
            browser.close()


if __name__ == '__main__':
    unittest.main()
