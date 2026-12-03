import pytest

import pycountry


@pytest.fixture
def countries():
    pycountry.countries._clear()
    yield pycountry.countries
    pycountry.countries._clear()


@pytest.fixture
def subdivisions():
    pycountry.subdivisions._clear()
    yield pycountry.subdivisions
    pycountry.subdivisions._clear()
