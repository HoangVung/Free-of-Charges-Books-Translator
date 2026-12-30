"""Offline unit tests for bounded empty prior response viewport re-observation."""
import unittest
from unittest.mock import Mock, patch
import gemini_web as g
import saved_result


class PriorResponseRecheck(unittest.TestCase):
    def setUp(self):
        self.chat='https://gemini.google.com/app/abcd1234abcd1234'
        self.page=Mock(url=self.chat,_book_chat=self.chat,_book_render_turns=False)
        self.details=dict(reason='empty_or_text_only_prior_response', query_count=3,
                          response_count=3, response_index=1, prior_response_kind='empty')
        self.observation={}

    def run_recheck(self, *, details=None, render=True, binding=True, second=None):
        details=self.details if details is None else details
        second=('proof','identity','media') if second is None else second
        def observe(*args, **kwargs):
            if mock_observe.call_count==1:
                kwargs['diagnostic'].update(phase='history',history_detail=details)
                raise ValueError('invalid history')
            if isinstance(second,Exception):
                raise second
            return second
        with patch.object(saved_result,'observe',side_effect=observe) as mock_observe, \
             patch.object(g,'_render_empty_prior_response',return_value=render) as renderer, \
             patch.object(g,'_render_source_turn',return_value=False), \
             patch.object(g,'guard'), \
             patch.object(saved_result,'pixels',return_value='source'):
            if isinstance(second,tuple):
                # Real observe returns a mapping, full identity and unique media.
                second=({'source':'source'},'identity','media')
            self.page.locator.return_value.first.locator.return_value.count.return_value=1
            self.renderer=renderer
            self.mock_observe=mock_observe
            return g._download_observation(g,self.page,self.chat,self.observation,
                                           render_viewport=True, viewport_binding=lambda:binding)

    def test_exact_empty_prior_requires_full_second_observation(self):
        result=self.run_recheck()
        self.assertEqual(result,({'source':'source'},'identity','media'))
        self.assertEqual(self.mock_observe.call_count,2)
        self.renderer.assert_called_once()
        self.assertTrue(self.observation['viewport_recheck_verified'])
        self.assertFalse(self.page._book_render_turns)

    def test_true_text_only_is_not_reobserved(self):
        with self.assertRaises(ValueError):
            self.run_recheck(details=dict(self.details,prior_response_kind='text_only'))
        self.renderer.assert_not_called()
        self.assertEqual(self.mock_observe.call_count,1)

    def test_no_raw_or_visible_text_remains_rejected(self):
        with self.assertRaises(ValueError):
            self.run_recheck(render=False)
        self.assertEqual(self.mock_observe.call_count,1)

    def test_changed_document_or_conversation_is_not_reobserved(self):
        with self.assertRaises(ValueError):
            self.run_recheck(binding=False)
        self.renderer.assert_not_called()
        self.assertEqual(self.mock_observe.call_count,1)

    def test_reobservation_refusal_or_empty_remains_rejected(self):
        for error in (ValueError('still empty'),g.ProviderResponseError('Tiếp tục','refusal')):
            with self.subTest(error=type(error).__name__),self.assertRaises(type(error)):
                self.run_recheck(second=error)
            self.assertEqual(self.mock_observe.call_count,2)
            self.assertFalse(self.observation.get('viewport_recheck_verified',False))
            self.assertFalse(self.page._book_render_turns)

    def test_unknown_or_late_response_index_not_eligible(self):
        for index in (0,3,None):
            with self.subTest(index=index):
                self.assertFalse(g._offscreen_empty_prior_response(dict(self.details,response_index=index)))
        self.assertFalse(g._offscreen_empty_prior_response(dict(self.details,response_count=4)))
