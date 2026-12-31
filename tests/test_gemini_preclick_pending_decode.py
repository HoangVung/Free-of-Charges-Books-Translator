"""Pre-hover result decode proof; all pages and locators mocked, no provider."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import gemini_web as g
import saved_result as sr
from desktop.web_api import _display_log


class PixelRead(unittest.TestCase):
    def test_pending_and_tainted_are_distinct(self):
        im=Mock()
        for token in ('pending_decode','invalid_shape','identity_changed'):
            im.evaluate.return_value=token
            with self.assertRaises(sr.PixelProofUnavailable) as exc:
                sr.pixels(im)
            self.assertEqual(exc.exception.category,token)
        im.evaluate.return_value='tainted'
        with self.assertRaises(sr.CanvasUnreadable):
            sr.pixels(im)
        im.evaluate.return_value='a'*64
        self.assertEqual(sr.pixels(im),'a'*64)


class Capture(unittest.TestCase):
    def setUp(self):
        self.chat='https://gemini.google.com/app/abcd1234abcd1234'
        self.page=Mock(url=self.chat,_book_chat=self.chat,_book_source='16_016.jpg',
                       _book_source_path=Path('/fixture/16_016.jpg'),_live_upload_fingerprint=(1,'sha'),
                       _direct_result=None,_book_manual_source_attestation=None)
        self.doc=self.page.evaluate_handle.return_value
        self.doc.evaluate.return_value=True
        self.diag={}
        self.proof=({'source':'s','result':'r','history':'h'},('identity',),'media')
        self.binding=('s','h','media')
    def run_capture(self, *, failure='pending', second=None, change=None):
        def observe(*args, **kwargs):
            if obs.call_count==1:
                if failure=='taint':
                    kwargs['diagnostic']['phase']='result_pixels_tainted'
                    raise sr.CanvasUnreadable()
                if failure=='shape':
                    kwargs['diagnostic']['phase']='result_pixels_shape'
                    raise sr.PixelProofUnavailable('invalid_shape')
                if failure=='generic':
                    kwargs['diagnostic']['phase']='result_pixels'
                    raise ValueError('no readable pixel')
                if failure=='normal':
                    return self.proof
                kwargs['diagnostic']['phase']='result_pixels_pending'
                kwargs['diagnostic'].pending_result_binding['binding']=self.binding
                raise sr.PixelProofUnavailable('pending_decode')
            self.assertEqual(kwargs['diagnostic'].pending_result_binding['binding'],self.binding)
            if isinstance(second,Exception): raise second
            kwargs['diagnostic']['phase']='pixel_or_history_mismatch'
            return self.proof if second is None else second
        with patch.object(g,'_local_source_fingerprint',return_value=(1,'sha')), \
             patch.object(g,'_result_dimensions',return_value=(100,100)), \
             patch.object(g,'sleep',side_effect=change) as waiting, \
             patch.object(g,'guard'),patch.object(g,'check_stop_requested'), \
             patch.object(sr,'observe',side_effect=observe) as obs:
            result=g._capture_download_proof(self.page,'media',self.diag)
        self.calls=obs.call_count; self.wait=waiting
        return result
    def test_pending_same_candidate_one_recheck(self):
        self.assertIsNotNone(self.run_capture())
        self.assertEqual(self.calls,2)
        self.wait.assert_called_once_with(.25)
        self.assertEqual(self.diag['capture'],'verified')
    def test_normal_no_extra_wait(self):
        self.assertIsNotNone(self.run_capture(failure='normal'))
        self.assertEqual(self.calls,1); self.wait.assert_not_called()
    def test_tainted_no_retry(self):
        self.assertIsNone(self.run_capture(failure='taint'))
        self.assertEqual(self.calls,1); self.wait.assert_not_called()
        self.assertEqual(self.diag['capture'],'result_pixels_tainted')
    def test_invalid_shape_no_retry(self):
        self.assertIsNone(self.run_capture(failure='shape'))
        self.assertEqual(self.calls,1); self.wait.assert_not_called()
    def test_generic_error_no_retry(self):
        self.assertIsNone(self.run_capture(failure='generic'))
        self.assertEqual(self.calls,1); self.wait.assert_not_called()
    def test_document_or_nodes_change_prevents_second_read(self):
        self.doc.evaluate.side_effect=[True,False]
        self.assertIsNone(self.run_capture())
        self.assertEqual(self.calls,1)
    def test_changed_chat_prevents_second_read(self):
        self.assertIsNone(self.run_capture(change=lambda *_:setattr(self.page,'url','https://gemini.google.com/app/ffff1234ffff1234')))
        self.assertEqual(self.calls,1)
    def test_second_pending_not_retried(self):
        self.assertIsNone(self.run_capture(second=sr.PixelProofUnavailable('pending_decode')))
        self.assertEqual(self.calls,2); self.wait.assert_called_once()
    def test_second_changed_media_rejected(self):
        self.assertIsNone(self.run_capture(second=(self.proof[0],self.proof[1],'newmedia')))
        self.assertEqual(self.calls,2)
    def test_changed_nodes_during_second_read_rejected(self):
        self.doc.evaluate.side_effect=[True,True,False]
        self.assertIsNone(self.run_capture())
        self.assertEqual(self.calls,2)
    def test_category_display_does_not_leak_private_data(self):
        view=_display_log('Gemini | live download pre-click: post_hover_identity; capture=result_pixels_tainted; recheck=SECRET\n')
        self.assertNotIn('SECRET',view); self.assertNotIn('result_pixels_tainted',view)
        self.assertIn('pixel',view)


class ObserveBinding(unittest.TestCase):
    def setUp(self):
        self.chat='https://gemini.google.com/app/abcd1234abcd1234'
        self.page=Mock(url=self.chat,_book_chat=self.chat)
        self.g=Mock(QUERY='query')
        self.source=self.page.locator.return_value.first.locator.return_value
        self.source.count.return_value=1
        self.result=Mock()
        self.result.evaluate.return_value='media'
        self.g.latest_responses.return_value.locator.return_value.all.return_value=[self.result]
        self.g._result_candidates.return_value=['media']
        self.g._history.return_value=('source',['a','b','c'],['d','e','f'])
        self.binding={}; self.diag=sr.PreDownloadObservation(self.binding)
    def observe(self):
        return sr.observe(self.g,self.page,self.chat,None,None,diagnostic=self.diag)
    def test_first_pending_binds_source_history_and_result_then_equal_succeeds(self):
        with patch.object(sr,'pixels',side_effect=['s',sr.PixelProofUnavailable('pending_decode'),'s','r']):
            with self.assertRaises(sr.PixelProofUnavailable): self.observe()
            self.assertEqual(self.diag['phase'],'result_pixels_pending')
            self.assertEqual(self.binding['binding'][0],'s')
            actual,_,media=self.observe()
            self.assertEqual((actual['source'],actual['result'],media),('s','r','media'))
    def test_changed_source_pixels_rejects_before_second_result_read(self):
        with patch.object(sr,'pixels',side_effect=['s',sr.PixelProofUnavailable('pending_decode'),'different']) as pixels:
            with self.assertRaises(sr.PixelProofUnavailable): self.observe()
            with self.assertRaises(ValueError): self.observe()
            self.assertEqual(pixels.call_count,3)
    def test_changed_history_rejects_before_second_result_read(self):
        with patch.object(sr,'pixels',side_effect=['s',sr.PixelProofUnavailable('pending_decode'),'s']) as pixels:
            with self.assertRaises(sr.PixelProofUnavailable): self.observe()
            self.g._history.return_value=('source',['a','b','c'],['d','e','changed'])
            with self.assertRaises(ValueError): self.observe()
            self.assertEqual(pixels.call_count,3)
    def test_tainted_result_does_not_create_pending_binding(self):
        with patch.object(sr,'pixels',side_effect=['s',sr.CanvasUnreadable()]):
            with self.assertRaises(sr.CanvasUnreadable): self.observe()
            self.assertEqual(self.diag['phase'],'result_pixels_tainted')
            self.assertEqual(self.binding,{})

if __name__=='__main__': unittest.main()
