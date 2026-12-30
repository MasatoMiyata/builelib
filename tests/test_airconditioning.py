import pytest
from pathlib import Path
from builelib.systems import airconditioning
from tests.test_utils import read_excel, read_json

# テストケースファイルのディレクトリ
TEST_DATA_DIR = Path(__file__).parent / "airconditioning"

# テストケースの定義
TEST_CASES = {
    "AHU_basic": "★空調設備テストケース一覧.xlsx",
}


def get_test_data():
    """テストデータを生成する"""
    test_to_try = []
    testcase_ids = []

    for case_name, filename in TEST_CASES.items():
        filepath = TEST_DATA_DIR / filename
        if not filepath.exists():
            continue

        testfiledata = read_excel(filepath)
        # ヘッダーをスキップ
        for row in testfiledata[1:]:
            case_id = row[0]
            json_path = TEST_DATA_DIR / f"ACtest_{case_id}.json"
            if not json_path.exists():
                continue

            inputdata = read_json(json_path)
            inputdata.setdefault("SpecialInputData", {})
            expectedvalue = row[4]

            test_to_try.append((inputdata, expectedvalue))
            testcase_ids.append(f"{case_name}_{case_id}")

    return test_to_try, testcase_ids


# テストデータの読み込み
test_data, test_ids = get_test_data()


@pytest.mark.parametrize("inputdata, expectedvalue", test_data, ids=test_ids)
def test_calc_airconditioning(inputdata, expectedvalue):
    resultJson = airconditioning.calc_energy(inputdata)
    assert resultJson["設計一次エネルギー消費量[MJ/年]"] == pytest.approx(expectedvalue, rel=0.0001, abs=0.0001)


@pytest.mark.parametrize(
    "case_id, expected_kw, expected_mwh",
    [
        # 回転数制御（最小流量比20%）。最後の区分は過負荷で定格の1.2倍。
        pytest.param(
            "Case014",
            [0.44, 0.44, 0.55, 0.77, 0.99, 1.21, 1.43, 1.65, 1.87, 2.09, 2.64],
            3.5651,
            id="variable-flow",
        ),
        pytest.param("Case013", [2.2] * 10 + [2.64], 5.9444, id="constant-flow"),
        # 台数制御なしで定流量・変流量が混在する場合は全台を定流量とみなす。
        pytest.param("Case001", [3.0] * 10 + [3.6], 7.812, id="mixed-flow"),
    ],
)
def test_secondary_pump_without_staging(case_id, expected_kw, expected_mwh):
    inputdata = read_json(TEST_DATA_DIR / f"ACtest_{case_id}.json")
    for group in inputdata["SecondaryPumpSystem"]["PUMP1"].values():
        group["isStagingControl"] = "無"

    result = airconditioning.calc_energy(inputdata)

    for mode in ("冷房", "暖房"):
        pump = result["PUMP"][f"PUMP1_{mode}"]
        assert pump["負荷率帯ごとの消費電力"] == pytest.approx(expected_kw)
    assert result["年間エネルギー消費量"]["二次ポンプ群[MWh]"] == pytest.approx(expected_mwh)


if __name__ == '__main__':
    pytest.main(["-q", __file__])
