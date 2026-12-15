"""Offline checks for sequence decisions and composition constraints."""
import unittest
from itertools import product

from direction import review
from vision import choose, portrait, transition


class EditorialTests(unittest.TestCase):
    def test_unknown_directions_and_cut_inside_syllable(self):
        shots = [dict(id=str(i), frames=n, prompt='Look behind', story='Look', outcome=str(i))
                 for i,n in enumerate([24,50,72,64,122])]
        report = review(dict(shots=shots), [dict(words=[dict(start=.6,end=1.3)])])
        self.assertEqual([n['code'] for n in report['notes']], ['inside-word','peak'])

    def test_global_choice_and_conditional_scores(self):
        groups = []
        for i, cut in enumerate(['normal','contrast','match','normal']):
            groups.append([dict(sha256=str(c), score=30+j, samples=[[[c],[0],[0]]]*5, cut=cut)
                           for j,c in enumerate([i,80,60])])

        def value(path):
            return sum(i['score'] for i in path)-sum(transition(a,b) for a,b in zip(path,path[1:]))

        result = choose(groups)
        paths = list(product(*groups))
        self.assertAlmostEqual(value(result), max(map(value,paths)))
        for i,row in enumerate(groups):
            for item in row:
                self.assertAlmostEqual(item['sequenceScore'],max(value(p) for p in paths if p[i] is item))

    def test_center_and_conflict(self):
        a = portrait([],None,1,1920,1080)
        self.assertEqual(a['source'],'center')
        self.assertEqual(a['offsets'],[656])
        self.assertTrue(a['warnings'])
        b = portrait([[0,[[.1,.2,.8],[.7,.8,.6]]]],None,12,1920,1080)
        self.assertEqual(b['source'],'face')
        self.assertTrue(any('fit together' in w for w in b['warnings']))
        self.assertTrue(any('caption' in w for w in b['warnings']))
        with self.assertRaises(ValueError):
            portrait([],[[2,.6],[1,.8]],3,1920,1080)


if __name__ == '__main__':
    unittest.main()
