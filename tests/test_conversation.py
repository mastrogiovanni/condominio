"""Chiusura delle conversazioni (pi_harness): dopo un risultato o dopo l'inattività la risposta
successiva parte da una trascrizione nuova, senza la storia; le trascrizioni vecchie restano."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from condominio import pi_harness
from condominio.impostazioni import SISTEMA
from condominio.pi_harness import Harness, PiResult, PiSession
from tests.comune import tenant


def harness(**values) -> Harness:
    return Harness(tenant(1, **values), SISTEMA.load({}))


def session_in(tmp: str) -> PiSession:
    s = PiSession("test", harness())
    s.session_dir = tmp
    s.state_file = os.path.join(tmp, pi_harness.CONVERSATION_STATE_FILE)
    return s


def transcript(tmp: str, name: str, age: float = 0) -> str:
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write('{"type":"session"}\n')
    ts = time.time() - age
    os.utime(path, (ts, ts))
    return path


class FakeProcess:
    returncode = None
    pid = 1

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


class CloseReasonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = session_in(self.tmp.name)

    def test_nothing_to_close_without_transcripts(self):
        self.assertIsNone(self.s.close_reason())

    def test_after_a_result_closes_only_after_the_short_wait(self):
        transcript(self.tmp.name, "a.jsonl")
        now = time.time()
        self.s.save_state({"ultima_attivita": now, "conclusa_da": "prepara_email_dati_personali"})
        self.assertIsNone(self.s.close_reason(now + pi_harness.CLOSE_AFTER_RESULT - 5))  # un seguito a caldo
        self.assertEqual(self.s.close_reason(now + pi_harness.CLOSE_AFTER_RESULT + 1),
                         "risultato: prepara_email_dati_personali")

    def test_without_a_result_closes_only_after_idle(self):
        transcript(self.tmp.name, "a.jsonl")
        now = time.time()
        self.s.save_state({"ultima_attivita": now})
        self.assertIsNone(self.s.close_reason(now + pi_harness.CLOSE_AFTER_RESULT + 60))
        self.assertEqual(self.s.close_reason(now + pi_harness.CLOSE_AFTER_IDLE + 1), "inattività")

    def test_old_chats_without_state_use_the_transcript_date(self):
        transcript(self.tmp.name, "a.jsonl", age=pi_harness.CLOSE_AFTER_IDLE + 60)
        self.assertEqual(self.s.close_reason(), "inattività")

    def test_already_closed_is_not_closed_again(self):
        transcript(self.tmp.name, "a.jsonl", age=pi_harness.CLOSE_AFTER_IDLE + 60)
        self.s.save_state({"nuova": True})
        self.assertIsNone(self.s.close_reason())

    def test_continue_flag_follows_the_state(self):
        self.assertIn("--continue", self.s.build_command())
        self.s.save_state({"nuova": True})
        self.assertNotIn("--continue", self.s.build_command())


class SendMessageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = session_in(self.tmp.name)
        self.commands = []
        self.results = []

        async def start_process():
            if not self.s.alive:
                self.commands.append(self.s.build_command())
                self.s.process = FakeProcess()
                self.s.started_with = self.s.harness.fingerprint()

        async def send(_command):
            pass

        async def read(_request_id):
            return self.results.pop(0)

        self.s.start_process, self.s._send, self.s._read_until_done = start_process, send, read

    async def ask(self, result: PiResult) -> PiResult:
        self.results.append(result)
        return await self.s.send_message("domanda")

    async def test_closed_after_result_keeps_old_transcript_and_identity(self):
        old = transcript(self.tmp.name, "vecchia.jsonl")
        identity = os.path.join(self.tmp.name, "identita-portale.json")
        with open(identity, "w") as f:
            json.dump({"soggetto": "Rossi Mario", "condominio": "Via Esempio 10", "tentativi": 1}, f)

        await self.ask(PiResult(text="Ecco le rate", concluding_tool="portale_rate_da_pagare"))
        self.assertIn("--continue", self.commands[0])
        self.assertEqual(self.s.load_state()["conclusa_da"], "portale_rate_da_pagare")

        # Il messaggio dopo, a distanza: si chiude e Pi riparte senza la storia
        state = self.s.load_state()
        state["ultima_attivita"] -= pi_harness.CLOSE_AFTER_RESULT + 1
        self.s.save_state(state)
        await self.ask(PiResult(text="Ecco di nuovo le rate"))
        self.assertEqual(len(self.commands), 2)
        self.assertNotIn("--continue", self.commands[1])
        closures = self.s.load_state()["chiusure"]
        self.assertEqual([(c["motivo"], c["trascrizione"]) for c in closures],
                         [("risultato: portale_rate_da_pagare", "vecchia.jsonl")])
        # Storia e costi restano per la dashboard, identità e limiti non cambiano
        self.assertTrue(os.path.isfile(old))
        with open(identity) as f:
            self.assertEqual(json.load(f)["soggetto"], "Rossi Mario")
        # Dopo la prima risposta della nuova conversazione, i riavvii riprendono quella
        self.assertNotIn("nuova", self.s.load_state())
        self.assertIn("--continue", self.s.build_command())

    async def test_follow_up_after_clarifying_question_is_not_closed_early(self):
        transcript(self.tmp.name, "a.jsonl")
        await self.ask(PiResult(text="Ecco le rate", concluding_tool="portale_rate_da_pagare"))
        await self.ask(PiResult(text="Vuole che le prepari l'e-mail?"))  # domanda, nessun risultato
        self.assertNotIn("conclusa_da", self.s.load_state())
        state = self.s.load_state()
        state["ultima_attivita"] -= pi_harness.CLOSE_AFTER_RESULT + 60
        self.s.save_state(state)
        await self.ask(PiResult(text="E-mail preparata", concluding_tool="prepara_email_dati_personali"))
        self.assertEqual(len(self.commands), 1)  # stesso processo, stessa conversazione
        self.assertNotIn("chiusure", self.s.load_state())

    async def test_changed_settings_restart_pi(self):
        transcript(self.tmp.name, "a.jsonl")
        await self.ask(PiResult(text="uno"))
        await self.ask(PiResult(text="due"))
        self.assertEqual(len(self.commands), 1)
        self.s.harness = harness(CONTATTI="nuovi")
        await self.ask(PiResult(text="tre"))
        self.assertEqual(len(self.commands), 2)
        self.assertIn("--continue", self.commands[1])  # la conversazione prosegue

    async def test_error_before_first_answer_keeps_the_new_conversation(self):
        transcript(self.tmp.name, "a.jsonl", age=pi_harness.CLOSE_AFTER_IDLE + 60)
        await self.ask(PiResult(error="timeout"))
        self.assertTrue(self.s.load_state()["nuova"])  # non si riprende la vecchia storia
        self.s.process.kill()
        await self.ask(PiResult(text="ok"))
        self.assertNotIn("--continue", self.commands[1])


class ConcludingToolTest(unittest.IsolatedAsyncioTestCase):
    async def run_events(self, events):
        s = PiSession("test", harness())
        lines = [json.dumps(e).encode() + b"\n" for e in events]

        class Stdout:
            async def readline(self):
                return lines.pop(0) if lines else b""

        s.process = mock.Mock(stdout=Stdout())
        return await s._read_until_done("r1")

    def end(self):
        return {"type": "agent_end", "messages": [{"role": "assistant", "content": [{"type": "text", "text": "ok"}],
                                                   "usage": {}}]}

    async def test_successful_concluding_tool_is_reported(self):
        r = await self.run_events([
            {"type": "tool_execution_end", "toolName": "portale_elenca_documenti", "isError": False},
            {"type": "tool_execution_end", "toolName": "portale_scarica_documento", "isError": False},
            self.end()])
        self.assertEqual(r.concluding_tool, "portale_scarica_documento")

    async def test_failed_or_preparatory_tools_do_not_conclude(self):
        r = await self.run_events([
            {"type": "tool_execution_end", "toolName": "identifica_condomino", "isError": False},
            {"type": "tool_execution_end", "toolName": "segnala_guasto", "isError": True},
            self.end()])
        self.assertIsNone(r.concluding_tool)


class SystemPromptTest(unittest.TestCase):
    """I recapiti di documenti/contatti.md finiscono nel prompt di sistema, al posto di {{CONTATTI}}."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.docs = os.path.join(self.tmp.name, "documenti")
        os.makedirs(self.docs)

    def render(self) -> str:
        with open(pi_harness.render_system_prompt(self.tmp.name, self.docs), encoding="utf-8") as f:
            return f.read()

    def test_contacts_replace_the_placeholder(self):
        with open(os.path.join(self.docs, "contatti.md"), "w", encoding="utf-8") as f:
            f.write("# Contatti utili\n\n- Amministratore: Studio Prova — prova@example.org\n")
        prompt = self.render()
        self.assertIn("- Amministratore: Studio Prova — prova@example.org", prompt)
        self.assertNotIn(pi_harness.CONTACTS_PLACEHOLDER, prompt)
        self.assertNotIn("# Contatti utili", prompt)  # il titolo del file non diventa un'altra sezione
        # i contatti stanno all'inizio, prima della descrizione di cosa può fare l'assistente
        self.assertLess(prompt.index("prova@example.org"), prompt.index("# Cosa puoi fare"))

    def test_contacts_from_the_settings_win(self):
        with open(os.path.join(self.docs, "contatti.md"), "w", encoding="utf-8") as f:
            f.write("dal file")
        with open(pi_harness.render_system_prompt(self.tmp.name, self.docs, "dalle impostazioni"), encoding="utf-8") as f:
            prompt = f.read()
        self.assertIn("dalle impostazioni", prompt)
        self.assertNotIn("dal file", prompt)

    def test_missing_contacts_do_not_leave_the_placeholder(self):
        prompt = self.render()
        self.assertIn(pi_harness.NO_CONTACTS, prompt)
        self.assertNotIn(pi_harness.CONTACTS_PLACEHOLDER, prompt)

    def test_command_uses_the_rendered_prompt(self):
        cmd = PiSession("test", harness()).build_command()
        path = cmd[cmd.index("--system-prompt") + 1]
        self.assertEqual(path, os.path.join(pi_harness.user_dir(1), "system.md"))  # uno per amministratore
        with open(path, encoding="utf-8") as f:
            self.assertNotIn(pi_harness.CONTACTS_PLACEHOLDER, f.read())


if __name__ == "__main__":
    unittest.main()
