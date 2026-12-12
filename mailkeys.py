#!/usr/bin/python3
import hashlib
import os
import imaplib
import logging
import email
import random
import zipfile
import binascii
from typing import Optional

from src.settings import SETTINGS
from datetime import datetime
from src.kdm import KDM
from src.mailbox import Mailbox
from src.signal import Signal

debuglevel = 1


class MailParser:
   CONFIGSECTION = 'Email'
   SCREENSECTION = 'Screen'

   def __init__(self, config: SETTINGS):
      self.logger = logging.getLogger(self.__class__.__name__)
      self.config = config
      self.M = Mailbox(debuglevel)
      self.dry = False
      self.messages = []
      self.titles = {}

   def dry_run(self):
      self.dry = True

   def add_key(self, key: KDM) -> None:
      """
      Create a message into the log that is worth to send to the user
      :param filename: name of the file
      :param kdm: KDM to announce
      """

      self.messages.append(key)
      title = key.title
      matching = key.valid_for_screen()
      if title not in self.titles:  # Create key in titles to tell if we have a matching key
         self.titles[title] = matching
      elif not self.titles[title]:  # Overwrite for the better
         self.titles[title] = matching

   def _mail_body(self):
      stylesheet = """.critical { color: red; }
      table { border-width: 2px; border-style: solid; }"""
      body = """<html lang="en">
<head><meta charset="UTF-8"><title>Title</title><style>"""+stylesheet+"""</style></head>
<body>
"""

      for kdm in self.messages:
         have_valid_key = self.titles.get(kdm.title, False)
         body += kdm.tohtml(have_valid_key) + "\n"
      return body + "\n</body>\n</html>"

   def _mail_header(self):
      critical = "⚠️" if any(key.criticalfrom() or key.criticaluntil() for key in self.messages) else ""
      nonmatch = "💀 UNGÜLTIG 💀 " if any(not valid for valid in self.titles.values()) else ""
      useless = "🤷" if any(not key.valid_for_screen() and self.titles[key.title] for key in self.messages) else ""
      count = (str(len(self.messages)) +" ") if len(self.messages) > 1 else ""
      return critical + nonmatch + useless + count + ",".join(set(key.shorttitle for key in self.messages)) + " Schlüssel geladen"

   def mail_report(self) -> None:
      if len(self.messages) > 0:
         self.M.self_mail(self._mail_header(), self._mail_body())

   def signal_report(self) -> Optional[str]:
      if len(self.messages) > 0:
         messages = ["Wir haben neue Schlüssel bekommen:",
                     "Ey buddy, ich habe das in den Mails gefunden:",
                     "Dude, neue Schlüssel sind da:",
                     "Diese Filme können wir jetzt auch schauen:",
                     "Frische KDMs, direkt aus dem Postfach:",
                     "Der Schlüsseldienst war da:",
                     "Popcorn vorbereiten, diese Filme sind freigeschaltet:",
                     "Gute Nachrichten aus dem Posteingang:",
                     "Neue Schlüssel, neues Glück:",
                     "Hab mal wieder Post bekommen, schau mal:",
                     "Tür auf für diese Filme:",
                     "Läuft! Folgende Schlüssel sind angekommen:",
                     "Moin, der Projektor darf sich freuen:",
                     "Alter, guck mal was reingekommen ist:",
                     "Wieder was zum Abspielen da:",
                     "Die Verleiher waren fleißig:",
                     "Freigabe erteilt für:",
                     "Kleines Update vom Schlüsselbrett:",
                     "Ab sofort spielbar:",
                     "Ich hab Schlüssel gefunden, die gehören bestimmt euch:"]
         msg = random.choice(messages) + "\n"
         for kdm in self.messages:
            have_valid_key = self.titles.get(kdm.title, False)
            msg += kdm.title + ('' if have_valid_key else " (voll ungueltig)") + "\n"
         return msg

   def run(self) -> list:
      STORED = "KinoStored"
      results = []
      self.logger.info(" ======================== " + datetime.now().isoformat() + " ==========================")
      typ, data = self.M.search(None, 'ALL')
      for num in data[0].split():
         typ, data = self.M.fetch(num, 'FLAGS')
         flags = imaplib.ParseFlags(data[0])
         if STORED in flags:
            self.logger.debug("-> Nachricht %s schon gespeichert" % num)
         if STORED not in flags or self.dry:
            typ, data = self.M.fetch(num, '(RFC822)')
            mail = email.message_from_bytes(data[0][1])
            uuid = mail.get('Message-ID')
            if uuid is None:
               uuid = hashlib.sha1(mail.get('From', '').encode())
               uuid.update(mail.get('Date', '').encode())
               uuid.update(mail.get('Subject', '').encode())
               uuid = binascii.hexlify(uuid.digest()).decode()
               self.logger.info("Erstelle eigene uuid: %s" % uuid)
            if uuid is None:
               self.logger.warning("%s: Keine UUID" % num)
            else:
               if self.config.query_uuid(uuid):
                  self.logger.debug(f"-> Nachricht {num}, UUID {uuid}, Subject: {mail['Subject']} schon prozessiert")
                  continue
               elif not self.dry:
                  self.config.add_uuid(uuid)
            self.logger.info('Ungelesene Nachricht #%s Subject:%s' % (num, mail["Subject"]))
            print(mail["Subject"])
            #    print 'Message %s Filename:%s\n' % (num, mail.get_filename())
            attachments = self.parse_mail(mail, count=num)
            if len(attachments) > 0:
               self.logger.info("Schluessel gespeichert von Machricht \"%s\"" % mail["Subject"])
               results.extend(attachments)
            if "DCP-Download" in mail["Subject"]:
               self.logger.info("%s ist Download mail" % num)
               if not self.dry:
                  self.M.forward(mail, self.config.get(self.CONFIGSECTION, "Notify"))
            if not self.dry:
               self.M.store(num, '+FLAGS', STORED)
      self.M.close()
      if not self.dry:
         deleted = self.config.clean_uuid_cache()
         self.logger.info("Removed from cache: %s" % deleted)
      return results

   def parse_mail(self, mail, count=1) -> list:
      attachments = []
      n = 1
      for part in mail.walk():
         self.logger.debug("----- part %d (%s) -----------" % (n, part.get_content_type()))
         self.logger.debug(str(part)[:160] + "...")
         if part.get_content_type() in ("application/zip", "application/octet-stream", "application/x-zip-compressed"):
            filename = part.get_filename()  # Content-Disposition: ...
            if filename is None:
               filename = part.get_param("name")  # Content-Type: application/zip; name=Feature_Keys_xyz.zip
            if filename is None:
               self.logger.debug("Dateiname konnte nicht ermittelt werden")
               filename = "attachment.zip"
            attachments.append([filename, part.get_payload(decode=True)])
         n += 1
      return attachments

   def store_attachments(self, attachments)->None:
      outdir = self.config.get(self.CONFIGSECTION, 'Basepath')
      for count, attachment in enumerate(attachments):
         filename, content = attachment
         tmpfile = "/tmp/msg%s_%s" % (count, filename)

         self.logger.info("Speichere attachment: " + tmpfile)
         with open(tmpfile, "wb") as f:
            f.write(content)
         # Now, unzip
         if zipfile.is_zipfile(tmpfile):
            dirname = outdir + "/" + os.path.splitext(os.path.basename(filename))[0]
            if not os.path.exists(dirname):
               os.mkdir(dirname)
            z = zipfile.ZipFile(tmpfile, mode="r")
            for memberfile in z.namelist():
               if os.path.exists(dirname + "/" + memberfile):
                  self.logger.info(memberfile + " existiert bereits")
               else:
                  self.logger.info("... " + memberfile)
                  if memberfile[-4:].lower() == '.xml':
                     member = z.extract(memberfile, dirname)
                     kdm = KDM.from_file(member)
                     kdm.for_screen(self.config.get(self.SCREENSECTION, 'pattern'))
                     if kdm.validfrom is not None:
                        logging.info("Is valid from: %s ... %s" % (kdm.validfrom, kdm.validuntil))
                        self.add_key(kdm)
                  else:
                     self.logger.info(" Endung " + memberfile[-4:] + " ist kein XML.")
            # Aufraeumen
            os.remove(tmpfile)
         else:
            self.logger.info("Kein ZIP")


if __name__ == '__main__':
   from argparse import ArgumentParser

   arg = ArgumentParser()
   arg.add_argument('--debug', '-v', help="Debugging", required=False, default=False, action="store_true")
   arg.add_argument('--dry-run', '-d', help="Dry-run", required=False, default=False, action="store_true")
   args = arg.parse_args()
   logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO)

   settings = SETTINGS()
   parser = MailParser(settings)
   if args.dry_run:
      parser.dry_run()
   attachments = parser.run()
   parser.store_attachments(attachments)
   parser.mail_report()
   message = parser.signal_report()
   if message is not None and settings.has_section('Signal'):
      s = Signal(settings.get('Signal', 'Account'))
      phone = settings.get('Signal', 'KdmTarget', fallback=None)
      if phone is not None:
         if args.dry_run:
            logging.info("Send signal to " + phone)
         else:
            s.send(message, phone)
      group = settings.get('Signal', 'KdmTargetGroup', fallback=None)
      if group is not None:
         if args.dry_run:
            logging.info("Send signal to " + group)
         else:
            s.sendGroup(message, group)
