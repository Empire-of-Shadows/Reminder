import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { User } from "../api/types";
import { DashHero } from "../_engine/components/DashHero";
import AppHeader from "../components/AppHeader";

/**
 * Public, unauthenticated privacy policy page.
 *
 * Follows the ecosystem "standard" (TheCodex / TheHost): a `dash-hero` header
 * over a numbered `legal-doc` body. Renders without a session - it tries to
 * load the signed-in user only to personalise the header, and ignores failures.
 */
const EFFECTIVE_DATE = "December 28, 2026";

export default function PrivacyPolicyPage() {
  const [user, setUser] = useState<User | null>(null);

  useEffect(() => {
    api.me().then(setUser).catch(() => {});
  }, []);

  return (
    <div className="app-layout">
      <AppHeader user={user} />
      <div className="page">
        <DashHero
          eyebrow="Legal"
          title="Privacy Policy"
          sub={`Effective ${EFFECTIVE_DATE}`}
        />

        <div className="legal-doc">
          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>1. Overview</h2>
            <p>
              This policy explains what data Imperial Reminder ("the bot", "we", "us") collects
              when you use the bot or the web dashboard, how we use it, and the choices you have.
              Imperial Reminder is part of the Empire of Shadows ecosystem and is a bump-reminder
              bot: it reminds your server to bump on listing sites. To notice that a bump happened
              it reads what other bots post, so it can spot a bump bot's success message. It
              does <strong>not</strong> keep that text in its database and does not track individual
              members.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>2. Information we collect</h2>
            <ul>
              <li>
                <strong>Discord account data</strong> provided through Discord login (OAuth): your
                user ID, username, global display name, and avatar, plus the servers you are in and
                your permissions in them, which we use for access control on the dashboard.
              </li>
              <li>
                <strong>Server bump configuration</strong>: which bump bots to track and when each
                was last bumped, the bump channel, the reminder role to ping, the timers channel,
                your custom reminder message, and which roles may manage these settings.
              </li>
              <li>
                <strong>A record of settings changes</strong>: when someone changes a server's
                setup from the in-Discord panel or the dashboard, we record who changed it, what
                changed, and when, so a server's managers can see their own history. These
                entries are removed automatically after a year. If you create a role from the
                panel, Discord's own audit log for that server also names you as the person who
                asked for it.
              </li>
              <li>
                <strong>Technical logs</strong>: the bot and the dashboard write log files so we can
                find faults and protect the service. They can hold your user ID and name beside
                something you did, such as changing a setting. When you use the dashboard they also
                hold your IP address. Old log files are deleted automatically. Logs are not part of
                an export or an erase request.
              </li>
              <li><strong>A session cookie</strong> that keeps you signed in to the dashboard.</li>
              <li>
                <strong>Feature counts</strong>: for each server, the bot counts how many times
                each of its commands and buttons is used per day. It does not record who used
                them. These counts are kept for about 13 months and then deleted automatically.
              </li>
              <li>
                <strong>Server details</strong>: the bot keeps each server's name, icon and
                member count, and updates them while it is in that server.
              </li>
              <li>
                <strong>Failed posts</strong>: when the bot is not allowed to post a reminder or
                countdown, it notes the server, the channel, the missing permission and when, so
                the server's managers can fix it. The note names no member and is deleted once a
                post works again.
              </li>
            </ul>
            <p className="muted">
              The bot reads what other bots post so it can recognise a bump bot's success message.
              It skips messages written by members: they are not read, stored or logged, in the bump
              channel or anywhere else. We do not track individual members' messages, activity, or
              profiles, so there is nothing personal to opt out of. Feature counts and server
              details are about a server as a whole and are never linked to you.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>3. How we use your data</h2>
            <p>
              We use this data to run bump reminders and gate the
              dashboard's settings to people who can manage a server. We do not sell your data and
              we do not show advertising.
            </p>
            <p>
              Feature counts and server details help us see which parts of the bot are used and
              look after it. A small number of Empire of Shadows staff, given permission to do
              so, can see these server-level figures for every server the bot is in: the list
              of servers with their names and member counts, and how often each command and
              button is used. They cannot see what any individual member does.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>4. Cookies</h2>
            <p>
              We use a single session cookie to identify your signed-in session on the dashboard.
              It is required for login to work. Sessions expire automatically after about 30 days,
              after which you will need to sign in again.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>5. Third parties</h2>
            <p>
              We rely on Discord for login and as the platform the bot runs on, and on our database
              and hosting infrastructure (MongoDB) to store the configuration above. Your dashboard
              session is shared across the Empire of Shadows ecosystem, so one login covers every
              bot dashboard. We do not share your data with advertisers or data brokers.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>6. Data retention</h2>
            <p>
              We keep a server's bump configuration until a manager changes it or the bot is
              removed from the server. When the bot is removed, the server's data is kept for 48
              hours: if the bot is invited back within that time, everything is kept as it was.
              After 48 hours the bot deletes the server's bump configuration and bump times, its
              daily feature counts, its server details (name, icon and member count), and any
              notes of failed posts. If the
              bot was removed while it was offline, the 48 hours start once the bot notices it is
              no longer in the server. Settings-change records are not deleted when the bot
              leaves: each is removed automatically one year after it was written, and older
              records that carry no such date are deleted with the rest of the server's data.
              Daily feature counts are otherwise deleted automatically after about 13 months.
              Login sessions expire automatically, and old log files are deleted automatically.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>7. Your choices and rights</h2>
            <p>
              Because the bot stores no personal activity, there is nothing for an individual
              member to opt out of. The <Link to="/me/privacy">Privacy &amp; Data</Link> page
              shows you how many settings-change records name your account, lets you download all of them as a
              file, and lets you erase them - for one server or for all of them.
            </p>
            <p>
              Erasure works by <strong>redaction, not deletion</strong>. A settings-change entry
              is the server's own record that something changed, and its managers rely on that
              history, so erasing removes your name and Discord ID from the entry while the
              entry itself stays.
            </p>
            <p>
              Server managers can view and change their server's configuration any time from the{" "}
              <Link to="/settings">Manage</Link> section of this dashboard or with{" "}
              <code>/admin panel</code> in Discord. Members with Manage Server can delete it at once
              with Delete Server Data in that panel, which keeps the settings-change records, or
              remove the bot from the server (the data is deleted 48 hours later). For anything the
              self-service page does not cover, contact{" "}
              <a href="mailto:support@eosofficial.club">support@eosofficial.club</a>.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>8. Children</h2>
            <p>
              You must meet Discord's minimum age requirement for your region to use the bot or the
              dashboard. We do not knowingly collect data from anyone below that age.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>9. Changes to this policy</h2>
            <p>
              We may update this policy from time to time. The effective date at the top of this
              page reflects the latest version, and we will note material changes where practical.
            </p>
          </section>

          <section className="section card">
            <h2 className="section-title" style={{ marginTop: 0 }}>10. Contact</h2>
            <p>
              Questions about this policy or your data can be sent to
              <a href="mailto:support@eosofficial.club"> support@eosofficial.club</a>.
            </p>
          </section>
        </div>
      </div>
    </div>
  );
}
