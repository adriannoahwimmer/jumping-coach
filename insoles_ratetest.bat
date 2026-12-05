@echo off
rem Measures how many pressure frames per second BOTH insoles deliver to this laptop over Bluetooth.
rem Switch both insoles on, keep them next to the laptop and close other apps that use them.
rem Takes about two minutes. Nothing is changed on the insoles; settings are restored afterwards.
cd /d "%~dp0"
echo Looking for the insoles (SMOLEsDevice-Left / SMOLEsDevice-Right)...
uv run --with bleak==3.1.0 python firmware\insoles\tools\ble_benchmark.py --scan
echo.
echo Test 1 of 2: 25 and 50 frames per second, both feet, 20 s each...
uv run --with bleak==3.1.0 python firmware\insoles\tools\ble_benchmark.py --transport frame --rates 25 50 --seconds 20 --settle-us 1000 --post-read-us 0 > data\insole_ratetest_1.json
type data\insole_ratetest_1.json
echo.
echo Test 2 of 2: 100 frames per second with shorter sensor settling, both feet, 20 s...
uv run --with bleak==3.1.0 python firmware\insoles\tools\ble_benchmark.py --transport frame --rates 100 --seconds 20 --settle-us 300 --post-read-us 0 > data\insole_ratetest_2.json
type data\insole_ratetest_2.json
echo.
echo Done. The results are in data\insole_ratetest_1.json and data\insole_ratetest_2.json
pause
