import tempfile
import unittest
from pathlib import Path

from omf.solvers.opendss import dssConvert as convert


def round_trip(text):
    original = convert.dssToTree(text, is_path=False)
    return convert.evilGldTreeToDssTree(convert.evilDssTreeToGldTree(original))


class DssConversionTests(unittest.TestCase):
    def test_implicit_phases_and_explicit_nodes_round_trip_together(self):
        text = """new object=line.a bus1=source bus2=primary.1.2.3
new object=transformer.t windings=3 buses=[primary,secondary,tertiary.3.0]
new object=regcontrol.reg transformer=t bus=secondary
new object=load.a bus1=secondary
"""
        self.assertEqual(round_trip(text), convert.dssToTree(text, is_path=False))

    def test_edit_and_switch_commands_keep_their_targets_and_order(self):
        text = """new object=circuit.test bus1=a
edit object=vsource.source pu=1.04
new object=line.a bus1=a bus2=b
open object=line.a term=1
close object=line.a term=1
edit object=line.a normamps=50
open object=line.a term=1
"""
        self.assertEqual(round_trip(text), convert.dssToTree(text, is_path=False))

    def test_shunts_and_two_terminal_sources_keep_their_bus_connections(self):
        text = """new object=reactor.shunt bus1=customer kvar=150
new object=capacitor.bank.2 bus1=customer.1.2.3 bus2=customer.0.0.0 kvar=150
new object=vsource.aux bus1=customer bus2=customer.0.0.0 pu=1.01
"""
        self.assertEqual(round_trip(text), convert.dssToTree(text, is_path=False))

    def test_meter_coordinates_follow_its_terminal_with_reused_equipment_names(self):
        text = """new object=line.service bus1=source bus2=town
setbusxy bus=source x=0 y=0
setbusxy bus=town x=10 y=5
new object=load.town bus1=town kw=40
new object=energymeter.service element=line.service terminal=2
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'model.dss')
            path.write_text(text)
            rows = convert.dssToOmd(path, None, write_out=False).values()
        for row in rows:
            if row['object'] in ('load', 'energymeter'):
                self.assertAlmostEqual(float(row['longitude']), 10, delta=.0002)
                self.assertAlmostEqual(float(row['latitude']), 5, delta=.0002)

    def test_native_targets_and_per_winding_edits_survive_import(self):
        text = """New Transformer.Service Phases=3 Windings=2 XHL=2
~ Wdg=1 Bus="North Side.1.2.3" kV=12.47 kVA=250 %R=.5
~ Wdg=2 Bus="South Side.1.2.3" kV=.48 kVA=250 %R=.75
New Loadshape.day npts=3 mult=(0.25 0.75 1.0)
Open Line.tie 2
"""
        rows = round_trip(text)
        self.assertEqual(rows[0]['buses'], '["north side.1.2.3","south side.1.2.3"]')
        self.assertEqual([(r['wdg'], r['kv'], r['%r']) for r in rows if r['!CMD'] == 'edit'],
                         [('1', '12.47', '.5'), ('2', '.48', '.75')])
        self.assertEqual(rows[3]['mult'], '(0.25 0.75 1.0)')
        self.assertEqual(rows[4], {'!CMD': 'open', 'object': 'line.tie', 'term': '2'})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'case.dss')
            convert.treeToDss(rows, path)
            self.assertEqual(convert.dssToTree(path), rows)


class GridlabdLoadConversionTests(unittest.TestCase):
    def check_power(self, device, expected_kw, expected_kvar, values=None):
        """Solve the emitted circuit and compare power delivered at the swing bus."""
        import opendssdirect as dss
        from omf.solvers.opendss.gldToDss import gldTreeToDss

        tree = {
            '1': dict(object='node', name='source', phases='ABCN', bustype='SWING', nominal_voltage=120),
            '2': {'name': 'device', 'parent': 'source', 'phases': 'ABCN', **device},
        }
        circuit = dss.NewContext()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'case.dss')
            gldTreeToDss(tree, path, values)
            circuit.Text.Commands(path.read_text().splitlines())
        circuit.Solution.Solve()
        self.assertTrue(circuit.Solution.Converged())
        kw, kvar = circuit.Circuit.TotalPower()
        self.assertAlmostEqual(-kw, expected_kw, delta=.001)
        self.assertAlmostEqual(-kvar, expected_kvar, delta=.001)

    def test_explicit_wye_and_delta_loads_add_to_default_phase_load(self):
        device = dict(object='load', constant_power_A='1000+200j', constant_power_A_real='1.5 kW',
                      constant_power_BN='2000+450j', constant_power_AB='5000+1500j')
        self.check_power(device, 8.5, 2.15)
        self.check_power(device, 8, 2.35, values={'device.constant_power_A': '1000+400j'})

    def test_delta_capacitor_delivers_rated_kvar_at_line_voltage(self):
        device = dict(object='capacitor', phases_connected='ABCD', capacitor_A='1 kVAr',
                      cap_nominal_voltage=120 * 3**.5, switchA='CLOSED')
        self.check_power(device, 0, -1)

    def test_negative_zip_load_preserves_reactive_direction(self):
        for pf in (.8, -.8):
            with self.subTest(pf=pf):
                device = dict(object='load', base_power_A=-1000, power_fraction_A=1, power_pf_A=pf)
                self.check_power(device, -.8, -.6 if pf > 0 else .6)

    def test_delta_zip_current_uses_phase_to_phase_voltage_angle(self):
        device = dict(object='load', phases='ABCD', base_power_A=1000, current_fraction_A=1, current_pf_A=1)
        self.check_power(device, 1.5, 3**.5 / 2)
