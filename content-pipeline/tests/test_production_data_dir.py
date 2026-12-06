"""Production bulk data follows CONTENT_DATA_DIR; fresh interpreters because config resolves paths at import."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]


class ProductionDataDirTests(unittest.TestCase):
    def run_script(self, script, **extra):
        with tempfile.TemporaryDirectory() as temporary:
            env = {k: v for k, v in os.environ.items() if k in ('PATH', 'HOME', 'SYSTEMROOT')}
            env.update(PYTHONPATH=str(APP), CONTENT_RUNTIME_MODE='production', TMP_ROOT=temporary)
            env.update({k: v.replace('{tmp}', temporary) for k, v in extra.items()})
            # cwd is empty, so load_dotenv finds no host .env to override the test environment.
            return subprocess.run([sys.executable, '-c', textwrap.dedent(script)], env=env, cwd=temporary,
                                  capture_output=True, text=True, timeout=90)

    def test_bulk_paths_move_and_the_rest_stays_in_the_source_tree(self):
        result = self.run_script('''
            import os
            from pathlib import Path
            root = Path(os.environ['CONTENT_DATA_DIR']); root.mkdir()
            import config
            import video.pexels_downloader as pex, video.image_generator as img
            moved = (config.VIDEO_OUTPUT_DIR, config.TIKTOK_QUEUE_DIR, config.HF_CSV_CACHE_DIR,
                     pex.CACHE_DIR, pex.PHOTO_CACHE_DIR, img.CACHE_DIR)
            for path in moved:
                assert Path(path).is_relative_to(root), path
            assert len(set(moved)) == len(moved)
            app = Path(config.__file__).resolve().parent
            for path in (config.DB_PATH, config.YOUTUBE_TOKEN_FILE, config.MUSIC_DIR, config.SUBTITLE_FONT):
                assert Path(path).is_relative_to(app), path
        ''', CONTENT_DATA_DIR='{tmp}/data')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])

    def test_unset_keeps_every_path_where_it_was(self):
        result = self.run_script('''
            from pathlib import Path
            import config
            import video.pexels_downloader as pex
            app = Path(config.__file__).resolve().parent
            assert config.VIDEO_OUTPUT_DIR == str(app / 'output')
            assert config.TIKTOK_QUEUE_DIR == str(app / 'queue_tiktok')
            assert config.HF_CSV_CACHE_DIR == str(app / 'data' / 'hf_csv_cache')
            assert pex.CACHE_DIR == str(app / 'video' / 'assets' / 'backgrounds' / 'cache')
        ''')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])

    def test_missing_volume_stops_instead_of_writing_to_the_source_tree(self):
        for value in ('{tmp}/absent', 'relative/data'):
            result = self.run_script('import config', CONTENT_DATA_DIR=value)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('CONTENT_DATA_DIR is not available', result.stderr)
        result = self.run_script('''
            import os
            from pathlib import Path
            tmp = Path(os.environ['TMP_ROOT']); (tmp / 'real').mkdir(); (tmp / 'link').symlink_to(tmp / 'real')
            import config
        ''', CONTENT_DATA_DIR='{tmp}/link')
        self.assertIn('CONTENT_DATA_DIR is not available', result.stderr)

    def test_explicit_hf_cache_setting_still_wins(self):
        result = self.run_script('''
            import os
            from pathlib import Path
            Path(os.environ['CONTENT_DATA_DIR']).mkdir()
            import config
            assert config.HF_CSV_CACHE_DIR == '/elsewhere/cache', config.HF_CSV_CACHE_DIR
        ''', CONTENT_DATA_DIR='{tmp}/data', HF_CSV_CACHE_DIR='/elsewhere/cache')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])


class RelocatePathsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old, self.new = self.root / 'old', self.root / 'new'
        for folder in (self.old / 'drama', self.new / 'drama'):
            folder.mkdir(parents=True)
        self.db = self.root / 'content.db'
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE videos (id INTEGER PRIMARY KEY, video_path TEXT, audio_path TEXT, '
                         'subtitle_path TEXT)')
            rows = [(1, 'drama/moved.mp4'), (2, 'drama/not-copied.mp4'), (3, 'drama/cleaned.mp4')]
            for video_id, name in rows:
                conn.execute('INSERT INTO videos (id, video_path) VALUES (?, ?)', (video_id, str(self.old / name)))
            conn.execute("INSERT INTO videos (id, video_path, audio_path) VALUES (4, '/other/place.mp4', '')")
            conn.execute('INSERT INTO videos (id, video_path) VALUES (5, ?)', (str(self.old) + '-sibling/x.mp4',))
        (self.new / 'drama/moved.mp4').write_text('v')
        (self.old / 'drama/not-copied.mp4').write_text('v')

    def paths(self):
        with sqlite3.connect(self.db) as conn:
            return dict(conn.execute('SELECT id, video_path FROM videos'))

    def test_only_rows_whose_file_arrived_are_rewritten(self):
        import config
        from storage import relocate_paths

        with patch.object(config, 'DB_PATH', str(self.db)):
            before = self.paths()
            planned = relocate_paths.relocate(str(self.old), str(self.new))
            self.assertEqual((planned['changed'], planned['waiting']), (2, 1))
            self.assertEqual(planned['columns_missing'], ['thumbnail_path'])
            self.assertEqual(self.paths(), before)
            relocate_paths.relocate(str(self.old), str(self.new), apply=True)
            after = self.paths()
            self.assertEqual(after[1], str(self.new / 'drama/moved.mp4'))
            self.assertEqual(after[2], before[2])
            self.assertEqual(after[3], str(self.new / 'drama/cleaned.mp4'))
            self.assertEqual((after[4], after[5]), (before[4], before[5]))
            self.assertEqual(relocate_paths.relocate(str(self.old), str(self.new), apply=True)['changed'], 0)
            with self.assertRaises(ValueError):
                relocate_paths.relocate(str(self.old), str(self.old))

    def test_the_command_line_runs_and_only_reports_without_apply(self):
        import config
        from storage import relocate_paths

        with patch.object(config, 'DB_PATH', str(self.db)):
            before = self.paths()
            stats = relocate_paths.main(['--from', str(self.old), '--to', str(self.new)])
            self.assertEqual(stats['changed'], 2)
            self.assertEqual(self.paths(), before)


if __name__ == '__main__':
    unittest.main()
