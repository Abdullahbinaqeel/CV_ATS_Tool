import unittest

from cvt import engine, scoring


class InstructionTests(unittest.TestCase):
    NOTES = ("Highlight Node.js where my real experience supports it. Highlight REST APIs where my real experience "
             "supports it.\nI'm available from March.\n- Keep it to one page.")

    def test_split(self):
        asks = engine.split_instructions(self.NOTES)
        self.assertEqual(len(asks), 4)
        self.assertEqual(asks[2], "I'm available from March.")
        self.assertEqual(asks[3], "Keep it to one page.")

    def test_prompt_lists_every_instruction(self):
        _, user = engine.build_tailor_prompt("template", "CV", "JD", {"notes": self.NOTES})
        self.assertIn("<candidate_instructions>", user)
        self.assertIn("3. I'm available from March.", user)
        self.assertIn("all 4 candidate instructions", user)
        self.assertIn("instructions", engine.schema("docx")["required"])

    def test_claimed_but_missing_is_caught(self):
        asks = engine.split_instructions(self.NOTES)
        d = {"instructions": [{"instruction": a, "status": "done", "where": "x"} for a in asks],
             "keywords": [{"term": "REST APIs", "variants": ["RESTful APIs"]}]}
        missing = scoring.check_instructions(d, asks, "Built RESTful APIs with Express.")
        self.assertEqual(missing, ["Node.js"])
        self.assertEqual(d["instructions"][0]["status"], "not_done")
        self.assertTrue(d["instructions"][1]["checked"])

    def test_explained_skip_not_retried(self):
        asks = ["Highlight Kubernetes where my real experience supports it."]
        d = {"instructions": [{"instruction": asks[0], "status": "not_done", "where": "No evidence."}]}
        self.assertEqual(scoring.check_instructions(d, asks, "Python"), [])

    def test_unreported_ask_shows(self):
        asks = ["I'm open to relocating.", "Use a confident, formal tone."]
        d = {"instructions": [{"instruction": "Formal tone", "status": "done", "where": "Summary"}]}
        scoring.check_instructions(d, asks, "")
        self.assertEqual(d["instructions"][0]["where"], "Not reported by the AI.")
        self.assertEqual(d["instructions"][1]["status"], "done")


if __name__ == "__main__":
    unittest.main()
