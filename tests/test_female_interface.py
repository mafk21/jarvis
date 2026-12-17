"""The female edition must use the existing male animation engine, not a substitute."""
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]/'apex_ui'

class FemaleInterfaceTests(unittest.TestCase):
    def test_same_animation_component_not_separate_sculpture(self):
        s=(ROOT/'components/ApexFemaleHumanoid.tsx').read_text()
        self.assertIn('import ApexMaleHumanoid',s)
        self.assertIn('appearance="female"',s)
        self.assertIn('trace={trace} reducedMotion={reducedMotion}',s)
        for rejected in ('SphereGeometry','sculpture()', 'ShaderMaterial','Canvas'):
            self.assertNotIn(rejected,s)

    def test_appearance_cache_keeps_only_current_decoded_assets(self):
        s = (ROOT / 'components/ApexMaleHumanoid.tsx').read_text()
        self.assertIn('cachedAssets?.appearance === appearance', s)
        self.assertIn('cachedAssets?.promise === promise', s)
        self.assertIn('cachedAssets = { appearance, promise }', s)
        self.assertNotIn('cachedParticleTiers', s)
        self.assertIn('appearance = "male"', s)
        self.assertIn('loadDecodedAssets(appearance)', s)
        self.assertIn('geometry.dispose()', s)

    def test_assets_and_palette_are_female_specific(self):
        s=(ROOT/'components/ApexMaleHumanoid.tsx').read_text()
        self.assertIn('/hologram/female_portrait.png',s)
        self.assertIn('/hologram/female_depth.png',s)
        self.assertIn('uniform float uFemale;',s)
        for name in ('female_portrait.png','female_depth.png'):
            public=ROOT/'public/hologram'/name
            self.assertTrue(public.exists())
            self.assertEqual(public.read_bytes(),(ROOT/'static_hud/hologram'/name).read_bytes())

    def test_actual_edition_selector_is_single_source_of_truth(self):
        page=(ROOT/'app/page.tsx').read_text()
        world=(ROOT/'components/ApexWorld.tsx').read_text()
        self.assertIn('@/components/ApexWorld',page)
        self.assertIn('activePersona',world)
        self.assertIn('isMale ? ApexMaleHumanoid : ApexFemaleHumanoid',world)
        self.assertIn('pulseSignal={humanoidPulse}',world)
        overlays=(ROOT/'components/JarvisHudOverlays.tsx').read_text()
        self.assertIn('onClick={() => choosePersona(pKey)}',overlays)
