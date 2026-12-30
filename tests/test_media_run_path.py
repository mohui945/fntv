import pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "server"))
import panel


def test_tv_run_wrappers_keep_vendor_bin_in_path():
    for body in (panel.MEDIA_TV_RUN_BODY, panel.MUSIC_TV_RUN_BODY):
        assert 'export PATH="/usr/local/bin:/usr/bin:/bin"' not in body
        assert 'FNOS_TV_VENDOR="${FNOS_TV_VENDOR:-/vol1/@appcenter/fnos-desktop/vendor}"' in body
        assert 'export PATH="$FNOS_TV_VENDOR/bin:' in body
