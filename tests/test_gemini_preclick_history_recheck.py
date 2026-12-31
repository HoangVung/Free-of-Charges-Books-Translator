"""Pre-click history re-observation must not relax source/result/history proof."""
import unittest
from unittest.mock import Mock, patch
import gemini_web as g
import saved_result as sr
from desktop.web_api import _display_log


class PreclickHistory(unittest.TestCase):
    def setUp(self):
        self.chat='https://gemini.google.com/app/abcd1234abcd1234'
        self.page=Mock(url=self.chat,_book_chat=self.chat,_book_render_turns=False)
        self.source=self.page.locator.return_value.first.locator.return_value
        self.source.count.return_value=1
        self.img=Mock();self.img.evaluate.return_value='media'
        self.details=dict(reason='empty_or_text_only_prior_response',prior_response_kind='empty',
                          response_index=1,query_count=3,response_count=3)
        self.obs=sr.PreDownloadObservation({});self.obs.update(phase='history',history_detail=self.details)
        self.obs.source_pixels='a'*64
        self.proof=({'source':'a'*64,'result':'b'*64,'history':'c'*64},('source','turns'),'media')
    def run_reobserve(self, *, render=True, binding=None, pixels=None, result=None, candidates=None):
        binding=Mock(return_value=True) if binding is None else binding
        pixels=['a'*64,'b'*64] if pixels is None else pixels
        candidates=['media'] if candidates is None else candidates
        result=self.proof if result is None else result
        def observe(*args, **kwargs):
            self.assertTrue(kwargs['diagnostic'] is self.obs)
            if isinstance(result,Exception): raise result
            return result
        with patch.object(g,'_result_candidates',return_value=candidates), \
             patch.object(g,'latest_responses') as last, patch.object(g,'guard'), \
             patch.object(g,'check_stop_requested'), \
             patch.object(sr,'pixels',side_effect=pixels) as read, \
             patch.object(g,'_render_empty_prior_response',return_value=render) as renderer, \
             patch.object(sr,'observe',side_effect=observe) as recheck:
            last.return_value.locator.return_value.all.return_value=[self.img]
            self.read=read;self.renderer=renderer;self.recheck=recheck
            return g._preclick_reobserve_empty_history(g,self.page,self.chat,'media',self.obs,binding)
    def test_exact_earlier_empty_requires_both_pre_render_pixels_and_full_history(self):
        self.assertEqual(self.run_reobserve(),self.proof)
        self.assertEqual(self.read.call_count,2)
        self.renderer.assert_called_once_with(self.page,self.details)
        self.recheck.assert_called_once()
        self.assertTrue(self.obs['viewport_recheck_verified'])
    def test_true_text_only_no_render(self):
        self.details['prior_response_kind']='text_only'
        with self.assertRaises(ValueError):self.run_reobserve()
        self.renderer.assert_not_called(); self.recheck.assert_not_called();self.read.assert_not_called()
    def test_prompt_mismatch_no_render(self):
        self.details['reason']='prompt_mismatch'
        with self.assertRaises(ValueError):self.run_reobserve()
        self.renderer.assert_not_called(); self.recheck.assert_not_called()
    def test_late_response_no_render(self):
        self.details['response_index']=3
        with self.assertRaises(ValueError):self.run_reobserve()
        self.renderer.assert_not_called()
    def test_missing_original_source_hash_no_render(self):
        self.obs.source_pixels=None
        with self.assertRaises(ValueError):self.run_reobserve()
        self.renderer.assert_not_called()
    def test_changed_source_pixels_no_render(self):
        with self.assertRaises(ValueError):self.run_reobserve(pixels=['d'*64])
        self.renderer.assert_not_called()
    def test_tainted_or_pending_result_no_render(self):
        for error in (sr.CanvasUnreadable(), sr.PixelProofUnavailable('pending_decode')):
            with self.subTest(type=type(error).__name__),self.assertRaises(type(error)):
                self.run_reobserve(pixels=['a'*64,error])
            self.renderer.assert_not_called();self.recheck.assert_not_called()
    def test_nonunique_or_changed_uri_no_render(self):
        for c in ([],['another'],['media','other']):
            with self.subTest(c=c), self.assertRaises(ValueError):self.run_reobserve(candidates=c)
            self.renderer.assert_not_called()
    def test_actual_absent_or_nonrendered_raw_never_rechecks(self):
        with self.assertRaises(ValueError):self.run_reobserve(render=False)
        self.renderer.assert_called_once();self.recheck.assert_not_called()
    def test_changed_nodes_before_scroll(self):
        with self.assertRaises(ValueError):self.run_reobserve(binding=Mock(side_effect=[True,False]))
        self.renderer.assert_not_called();self.recheck.assert_not_called()
    def test_changed_document_during_scroll(self):
        with self.assertRaises(ValueError):self.run_reobserve(binding=Mock(side_effect=[True,True,False]))
        self.renderer.assert_called_once();self.recheck.assert_not_called()
    def test_changed_source_result_or_uri_after_render_never_proof(self):
        changes=[({'source':'kill','result':'b'*64},('identity',),'media'),
                 ({'source':'a'*64,'result':'different'},('identity',),'media'),
                 (self.proof[0],self.proof[1],'another')]
        for changed in changes:
            self.obs=sr.PreDownloadObservation({});self.obs.update(phase='history',history_detail=self.details);self.obs.source_pixels='a'*64
            with self.subTest(changed=changed),self.assertRaises(ValueError):self.run_reobserve(result=changed)
            self.recheck.assert_called_once()
    def test_real_refusal_after_render_still_propagates(self):
        with self.assertRaises(g.ProviderResponseError):
            self.run_reobserve(result=g.ProviderResponseError('test','refusal'))
        self.recheck.assert_called_once()
    def test_safe_fixed_history_category_no_private_content(self):
        self.obs['history_detail']['private']='secret'
        self.assertEqual(g._preclick_history_category(self.obs),'history_empty_prior_response')
        line='Gemini | live download pre-click: post_hover_identity; capture=history_empty_prior_response; recheck=SECRET\n'
        view=_display_log(line)
        self.assertNotIn('SECRET',view);self.assertNotIn('secret',view)
        self.assertIn('lịch sử:',view)

if __name__=='__main__':unittest.main()
