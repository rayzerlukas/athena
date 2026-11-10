from athena.app import main

from athena import __version__


def test_version():
    assert __version__


def test_main_runs():
    main()
