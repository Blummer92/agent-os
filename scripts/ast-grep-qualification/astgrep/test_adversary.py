import importlib.util
import unittest
from adversary import CONTROL, check, reference, sha1_blob, side


class AdversarialReference(unittest.TestCase):
    def pairs(self, name):
        lhs, rhs, _ = CONTROL[name]
        return [(q['rule'],q['line_start']) for q in side(lhs,reference)], [(q['rule'],q['line_start']) for q in side(rhs,reference)]

    def test_absent_pattern_does_not_prove_removed_semantics(self):
        lhs,rhs=self.pairs('equivalent-guard-refactor')
        self.assertEqual(lhs,[('text-guard',2)])
        self.assertEqual(rhs,[])
        self.assertIn("else '(blank)'",CONTROL['equivalent-guard-refactor'][1])

    def test_observed_local_order_not_path_order(self):
        lhs,rhs=self.pairs('conditionally-reversed')
        self.assertEqual(lhs,[('normalize-label',2),('preview-label',3)])
        self.assertEqual(rhs,[('normalize-label',4),('preview-label',3)])
        self.assertIn('if ready:',CONTROL['conditionally-reversed'][1])

    def test_locus_only_fallback(self):
        lhs,rhs=self.pairs('fallback-added')
        self.assertEqual(lhs,[('format-count',2)])
        self.assertEqual(rhs,[('default-caption',5),('format-count',3),('handler-value-error',4)])

    def test_count_transition_observed_as_label_change(self):
        lhs,rhs=self.pairs('display-transition-label')
        self.assertEqual(lhs,[('queued',2)])
        self.assertEqual(rhs,[('done',2)])

    def test_different_except_type_preserves_span(self):
        lhs,rhs=self.pairs('exception-broadened')
        self.assertIn(('handler-value-error',4),lhs)
        self.assertIn(('handler-exception',4),rhs)

    def test_revision_check_recorded_with_scope(self):
        lhs,rhs=self.pairs('revision-comparison-withdrawn')
        self.assertIn(('validation',2),lhs)
        self.assertNotIn('validation',[key for key,_ in rhs])

    def test_matching_digest_gate(self):
        d=b'pass\n'
        self.assertEqual(check(d,sha1_blob(d)), 'pass\n')
        with self.assertRaisesRegex(ValueError,'pin-mismatch'):
            check(d,sha1_blob(b'pass'))

    @unittest.skipUnless(importlib.util.find_spec("ast_grep_py"),"native dependency not present")
    def test_native_pattern_locates_benign_fallback(self):
        from adversary import native
        lhs,rhs,_=CONTROL['fallback-added']
        self.assertNotIn("default-caption",[c["rule"] for c in native(lhs)])
        self.assertIn("default-caption",[c["rule"] for c in native(rhs)])


if __name__=='__main__': unittest.main()
