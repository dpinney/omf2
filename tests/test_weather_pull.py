import csv
import json
import tempfile
from datetime import datetime, timedelta
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from omf import weather
from omf.models import weatherPull


class WeatherPullTests(unittest.TestCase):
    def download(self, source, payload, **options):
        response = SimpleNamespace(status_code=200, text=payload, content=payload.encode(),
                                   iter_lines=lambda: payload.encode().splitlines())
        inputs = dict(source=source, LatInput='42', LonInput='-71', pullCDSCoperData='off', **options)
        with tempfile.TemporaryDirectory() as folder, patch.object(weather.requests, 'get', return_value=response) as get:
            result = weatherPull.work(folder, inputs)
            rows = (Path(folder) / 'weather.csv').read_text().splitlines()
            self.assertEqual([float(row) for row in rows], result['rawData'])
            return result, get.call_args

    def test_asos_latest_numeric_reading_and_calendar_boundaries(self):
        payload = """station,valid,tmpc
ABC,2019-12-31 23:59,11
ABC,2020-01-01 00:01,-99
ABC,2020-01-01 01:35,0
ABC,2020-01-01 01:10,7
ABC,2020-01-01 01:42,M
ABC,2020-02-29 00:18,-1.5
ABC,2020-12-31 23:51,2.75
ABC,2021-01-01 00:20,123"""
        options = dict(stationASOS='ABC', weatherParameterASOS='tmpc')
        out, _ = self.download('ASOS', payload, year='2020', **options)
        self.assertEqual(len(out['rawData']), 8784)
        self.assertEqual(out['errorCount'], 8780)
        self.assertEqual(out['rawData'][:3], [-99, 0, -9999])
        self.assertEqual(out['rawData'][1416], -1.5)
        self.assertEqual(out['rawData'][-1], 2.75)
        ordinary, _ = self.download('ASOS', payload, year='2019', **options)
        self.assertEqual(len(ordinary['rawData']), 8760)
        self.assertEqual(ordinary['rawData'][-1], 11)

    def test_uscrn_interpolation_uses_each_instruments_valid_range(self):
        rows = [[-1, 50], [10, -1], [20, 10], [-1, 30], [40, -1]]
        fields = [weather.USCRNDataType(i, -1) for i in (0, 1)]
        result = weather._extract_data(rows, fields)
        self.assertEqual(result, [[10, 50], [10, 30], [20, 10], [30, 30], [40, 30]])
        self.assertEqual(weather._extract_data([[-1, 50], [10, -1]], fields), [[10, 50], [10, 50]])
        with self.assertRaisesRegex(ValueError, 'column 2'):
            weather._extract_data([[10, -1], [20, -1]], fields)

    def test_feeder_weather_aligns_wind_and_temperature_after_missing_rows(self):
        start = datetime(2020, 2, 28, 23)
        def station_data(year, station, frequency):
            hourly = frequency == 'hourly'
            step = timedelta(minutes=60 if hourly else 5)
            rows = []
            for i in range(4 if hourly else 48):
                if i == (2 if hourly else 3):
                    continue
                day, clock = (start + (i + 1) * step).strftime('%Y%m%d %H%M').split()
                row = ['23907', day, clock, day, clock] + ['0'] * 33
                if hourly:
                    row[8], row[26] = str(10 * i), '50'
                else:
                    row[21] = str(i // 12 + 1)
                rows.append(row)
            return rows

        with tempfile.TemporaryDirectory() as folder:
            feeder = Path(folder, 'f.omd')
            feeder.write_text(json.dumps({'tree': {'1': {'clock': 'clock', 'timezone': 'UTC0'}}}))
            with patch.object(weather, '_get_USCRN_data', side_effect=station_data):
                weather.attachHistoricalWeather(str(feeder), 2020, 'station')
            result = json.loads(feeder.read_text())
            rows = list(csv.reader(result['attachments']['uscrn-weather-data.csv'].splitlines()))[1:]
        self.assertEqual(result['tree']['1']['starttime'], "'2020-02-28 23:00:00'")
        self.assertEqual([r[0] for r in rows], ['2:28:23:0:0', '2:29:0:0:0', '2:29:1:0:0', '2:29:2:0:0'])
        self.assertEqual([float(r[1]) for r in rows], [32, 50, 68, 86])
        for i, row in enumerate(rows):
            self.assertAlmostEqual(float(row[2]), (i + 1) / 0.44704, places=4)

    def test_feeder_weather_includes_the_last_local_evening_from_next_utc_archive(self):
        start = datetime(2020, 12, 31, 22)
        def station_data(year, station, frequency):
            step = 60 if frequency == 'hourly' else 5
            rows = []
            for minute in range(0, 11 * 60, step):
                stamp = start + timedelta(minutes=minute)
                if stamp.year != year:
                    continue
                end = stamp + timedelta(minutes=step)
                day, clock = end.strftime('%Y%m%d %H%M').split()
                local_day, local_clock = (end - timedelta(hours=8)).strftime('%Y%m%d %H%M').split()
                row = ['23907', day, clock, local_day, local_clock] + ['0'] * 33
                row[8], row[21] = str(minute // 60), '3'
                rows.append(row)
            return rows

        with tempfile.TemporaryDirectory() as folder:
            feeder = Path(folder, 'f.omd')
            feeder.write_text(json.dumps({'tree': {'1': {'clock': 'clock', 'timezone': 'PST+8PDT'}}}))
            with patch.object(weather, '_get_USCRN_data', side_effect=station_data):
                weather.attachHistoricalWeather(str(feeder), 2020, 'station')
            result = json.loads(feeder.read_text())
            rows = list(csv.reader(result['attachments']['uscrn-weather-data.csv'].splitlines()))[1:]
        self.assertEqual(result['tree']['1']['starttime'], "'2020-12-31 14:00:00'")
        self.assertEqual([row[0] for row in rows], [f'12:31:{h}:0:0' for h in range(14, 24)])
        self.assertEqual(float(rows[-1][1]), 48.2)

    def test_uscrn_preserves_utc_hour_endings_and_gaps(self):
        payload = """12345 20200229 0100 20200228 1900 2.2 -98.08 30.62 1 2 3 4 5 500 0
12345 20200229 0300 20200228 2100 2.2 -98.08 30.62 1 2 3 4 5 600 1
12345 20210101 0000 20201231 1800 2.2 -98.08 30.62 1 2 3 4 5 0 0"""
        out, _ = self.download('USCRN', payload, year='2020', stationUSCRN='TX_Austin_33_NW',
                               weatherParameterUSCRN='SOLARAD')
        self.assertEqual(len(out['rawData']), 8784)
        self.assertEqual(out['rawData'][1416:1419], [500, -9999, -99999])
        self.assertEqual(out['rawData'][-1], 0)
        self.assertEqual(out['errorCount'], 8782)

    def test_pirate_cache_reuses_other_parameters_but_never_other_units(self):
        si = [{'time': 1577836800, 'temperature': 0},
              {'time': 1577840400, 'temperature': 2, 'pressure': 1010}]
        us = [{'time': 1577836800, 'temperature': 32}]
        with tempfile.TemporaryDirectory() as folder, patch.object(weather, '_pirateHours', side_effect=[si, us]) as fetch:
            weather.pullPirateWeather(2020, 42, -71, 'temperature', path=folder)
            cached = weather.pullPirateWeather('2020', 42, -71, 'pressure', path=folder)
            self.assertEqual(cached[:2], [-9999, 1010])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(weather.pullPirateWeather(2020, 42, -71, 'temperature', units='us', path=folder)[0], 32)
            self.assertEqual(fetch.call_count, 2)

    def test_pirate_weather_local_days_cover_the_utc_year(self):
        def response(url):
            hours = []
            if '2020-01-01T00:00:00Z' in url:
                hours = [{'time': 1577833200, 'temperature': -8},  # Previous UTC year
                         {'time': 1577836800, 'temperature': 0}, {'time': 1577844000, 'temperature': 2}]
            elif '2020-12-31T23:00:00Z' in url:
                hours = [{'time': 1609455600, 'temperature': 3}, {'time': 1609459200, 'temperature': 99}]
            return SimpleNamespace(status_code=200, json=lambda: {'hourly': {'data': hours}})

        with patch.object(weather.requests, 'get', side_effect=response):
            values = weather.pullPirateWeather(2020, 42, -71, 'temperature', api_key='test')
        self.assertEqual(len(values), 8784)
        self.assertEqual(values[:3], [0, -9999, 2])
        self.assertEqual(values[-1], 3)

    def test_nsrdb_hourly_leap_day_and_saved_albedo_label(self):
        payload = """Source,Location ID,City,State,Country,Latitude,Longitude,Time Zone,Elevation,Version
NSRDB,123,,ST,US,42,-71,0,10,1
Year,Month,Day,Hour,Minute,Surface Albedo
2020,2,29,0,30,0.20
2020,3,1,0,30,0.30"""
        out, call = self.download('NSRDB', payload, year='2020', weatherParameterNSRDB='Surface Albedo Pressure')
        self.assertEqual(call.kwargs['params']['interval'], 60)
        self.assertEqual(call.kwargs['params']['leap_day'], 'true')
        self.assertEqual(out['rawData'][1416], 0.2)
        self.assertEqual(out['rawData'][1440], 0.3)
        self.assertEqual(out['errorCount'], 8782)

    def test_forecast_uses_named_layout_and_crosses_year_without_padding(self):
        payload = """<dwml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><data>
            <time-layout><layout-key>other</layout-key></time-layout>
            <time-layout><layout-key>t</layout-key>
                <start-valid-time period-name="evening">2025-12-31T17:00:00-05:00</start-valid-time>
                <start-valid-time>2025-12-31T19:00:00-05:00</start-valid-time>
                <start-valid-time>2025-12-31T21:00:00-05:00</start-valid-time>
                <start-valid-time>2026-01-01T04:00:00Z</start-valid-time>
            </time-layout>
            <parameters><temperature time-layout="t">
                <value>1.5</value><value>0</value><value xsi:nil="true"/><value>-3</value>
            </temperature></parameters></data></dwml>"""
        out, _ = self.download('ndfd', payload, ndfdParam='temp')
        self.assertEqual(out['startDate'], '2025-12-31T22:00:00Z')
        self.assertEqual(out['rawData'], [1.5, 1.5, 0, 0, -9999, -9999, -3])
        self.assertEqual(out['errorCount'], 2)

    def test_explicit_forecast_end_leaves_a_gap(self):
        payload = """<dwml><data><time-layout><layout-key>t</layout-key>
            <start-valid-time>2020-02-29T02:00:00Z</start-valid-time>
            <end-valid-time>2020-02-29T04:00:00Z</end-valid-time>
            <start-valid-time>2020-02-29T06:00:00Z</start-valid-time>
            <end-valid-time>2020-02-29T07:00:00Z</end-valid-time>
            </time-layout><parameters><temperature time-layout="t">
            <value>3</value><value>2</value></temperature></parameters></data></dwml>"""
        out, _ = self.download('ndfd', payload, ndfdParam='temp')
        self.assertEqual(out['rawData'], [3, 3, -9999, -9999, 2])
