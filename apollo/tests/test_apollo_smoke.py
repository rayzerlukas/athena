from apollo.app import main

from apollo import __version__


def test_version():
    assert __version__


def test_main_runs():
    main()
