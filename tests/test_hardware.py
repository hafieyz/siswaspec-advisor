"""CPU and GPU levels from the strings spec extraction actually produces.

Every string here appears in data/model-specs.json (December 2026). If a new
string is misread, add it here with the level it should get.
"""
import pytest

from advisor.hardware import cpu_level, gpu_level


@pytest.mark.parametrize('cpu, level', [
    # entry: never recommended
    ('Intel N95', 0), ('Intel N150', 0), ('Celeron N4500', 0), ('i7-8500Y', 0),
    ('AMD 3500U', 0), ('Ryzen 3 3250U', 0), ('Ryzen 3 7320U', 0), ('i3-1115G4', 0),
    ('i3-10th Gen', 0), ('i7-7500U', 0), ('i5-3210M', 0), ('i7 5th gen', 0), ('i7-6700', 0),
    # basic
    ('i5 8th Gen', 1), ('i5-10210U', 1), ('i7-10510U', 1), ('i5-1035G1', 1), ('i3-1215U', 1),
    ('Ryzen 5 2000 Series', 1),
    # capable
    ('i5-1135G7', 2), ('i7-1185G7', 2), ('i5-1240P', 2), ('i7-1355U', 2), ('i5 12th Gen', 2),
    ('Core Ultra 7 258V', 2), ('Ryzen 5 5600U', 2), ('Ryzen 5 7530U', 2), ('Snapdragon X Plus', 2),
    ('i7-9750H', 2), ('i5-10500H', 2), ('i9-8950HK', 2), ('i9-10th', 2), ('Core i9', 2), ('Apple M1', 2),
    # performance
    ('i7-13620H', 3), ('i5-13420H', 3), ('i9-14900HX', 3), ('Ultra 5 225H', 3), ('Core 5 210H', 3),
    ('Ryzen 7 7735HS', 3), ('R9 8945HX', 3), ('Ryzen 7 H 260', 3), ('Ryzen AI 9 HX370', 3),
    ('Ryzen AI 7', 3), ('Ryzen AI MAX 390', 3), ('Apple M3', 3),
    # can't tell: no generation, typo, or a phone chip
    ('i7', None), ('Core i5', None), ('Ryzen 5', None), ('i3-100U', None),
    ('Snapdragon 8 Elite Gen 5', None), ('', None), (None, None),
])
def test_cpu_level(cpu, level):
    assert cpu_level(cpu) == level


@pytest.mark.parametrize('gpu, level', [
    ('MX330', 0), ('GTX 960M 2GB', 0), ('940M', 0), ('NVIDIA GeForce 920', 0), ('GTX 870M', 0),
    ('Quadro K1100M', 0),
    ('GTX 1050', 1), ('GTX 1650 4GB', 1), ('RTX 2050 4GB', 1), ('RTX3050 4GB', 1), ('RTX 3050 Ti', 1),
    ('Radeon RX 5000M', 1),
    ('RTX 4050 6GB', 2), ('RTX5060', 2), ('RTX 2070 Super Max Q', 2), ('RTX3060 Max-Q', 2),
    ('RX6700M 10GB', 2), ('RTX 4090 16GB', 2),
    ('NVIDIA (unspecified)', None), ('GTX (unspecified)', None), ('NVIDIA Quadro', None), (None, None),
])
def test_gpu_level(gpu, level):
    assert gpu_level(gpu) == level
