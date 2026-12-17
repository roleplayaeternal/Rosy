function recruitmentHandler_(response,form){

const CONFIG = {
  WEBHOOK_NAME: "Rosehaven Recruitment",
  POLL_HOURS: 72,
  MESSAGE_LIMIT: 1900,

  // Optional forum tag IDs.
  FORUM_TAG_IDS: [],

  ROLES: [
    {
      name: "Knight",
      pattern: /^knight\b/i,
      section: /moderator questions/i,
      manager: "1576120810370900038"
    },
    {
      name: "Emissary",
      pattern: /^emissary\b/i,
      section: /partner manager questions/i,
      manager: "1576120492367290611"
    },
    {
      name: "Steward",
      pattern: /^steward\b/i,
      section: /event host questions/i,
      manager: "1576120737088012469"
    },
    {
      name: "Common Advocate",
      pattern: /^common advocate\b/i,
      section: /union representative questions/i,
      manager: "1576121406687809657"
    },
    {
      name: "Freeform RP Staff",
      pattern: /^(magister|freeform rp|freeform roleplay)\b/i,
      section: /freeform roleplay staff/i,
      manager: "1576121057901940756"
    },
    {
      name: "Ævernaught RP Staff",
      pattern: /^(aevermagi|aevernaught)\b/i,
      section: /aevernaught roleplay staff/i,
      manager: "1576121057901940756"
    }
  ]
};


// ─────────────────────────────────────────
// FORM SUBMISSION
// ─────────────────────────────────────────

function onApplicationSubmit(e) {
  if (!e || !e.response) {
    throw new Error(
      "This function requires a form submission."
    );
  }

  postApplication_(e.response, e.source);
}


function postApplication_(response, form) {
  const webhook = getWebhook_();
  const props = PropertiesService.getScriptProperties();
  const lock = LockService.getScriptLock();

  lock.waitLock(30000);

  try {
    form = form || FormApp.getActiveForm();

    const key = "RH_APPLICATION_" + response.getId();

    const state = JSON.parse(
      props.getProperty(key) || "{}"
    );

    if (state.complete) {
      console.log("Application already posted.");
      return;
    }

    const application = readApplication_(response, form);
    if (response.verifiedId) application.applicant = response.verifiedUsername + " (" + response.verifiedId + ")";
    const messages = buildMessages_(application);

    // Create the forum thread.
    if (!state.threadId) {
      const payload = {
        thread_name: makeThreadName_(application),
        content: messages[0],
        allowed_mentions: {
          parse: []
        }
      };

      if (CONFIG.FORUM_TAG_IDS.length) {
        payload.applied_tags = CONFIG.FORUM_TAG_IDS;
      }

      const result = sendWebhook_(webhook, payload);

      if (!result.channel_id) {
        throw new Error("Discord returned no thread ID.");
      }

      state.threadId = result.channel_id;
      state.nextMessage = 1;

      props.setProperty(key, JSON.stringify(state));
    }

    // Post remaining application answers.
    for (
      let i = state.nextMessage || 1;
      i < messages.length;
      i++
    ) {
      sendWebhook_(webhook, {
        content: messages[i],
        allowed_mentions: {
          parse: []
        }
      }, state.threadId);

      state.nextMessage = i + 1;

      props.setProperty(key, JSON.stringify(state));
    }

    // Deduplicate management pings.
    const managers = [...new Set(
      application.roles.map(role => role.manager)
    )];

    const mentions = managers.map(
      id => "<@&" + id + ">"
    ).join(" ");

    // Create the recruitment poll.
    if (!state.complete) {
      const payload = {
        allowed_mentions: {
          parse: [],
          roles: managers
        },

        poll: {
          question: {
            text: "Should we hire this person?"
          },

          answers: [
            {
              poll_media: {
                text: "Yes",
                emoji: {
                  name: "✅"
                }
              }
            },
            {
              poll_media: {
                text: "No",
                emoji: {
                  name: "❌"
                }
              }
            }
          ],

          duration: CONFIG.POLL_HOURS,
          allow_multiselect: false,
          layout_type: 1
        }
      };

      if (mentions) {
        payload.content = mentions;
      }

      const poll = sendWebhook_(
        webhook,
        payload,
        state.threadId
      );

      state.pollId = poll.id;
      state.complete = true;

      props.setProperty(key, JSON.stringify(state));
    }

    console.log(
      "Application posted to thread " + state.threadId
    );

  } finally {
    lock.releaseLock();
  }
}


// ─────────────────────────────────────────
// READ AND ORGANIZE APPLICATION
// ─────────────────────────────────────────

function readApplication_(response, form) {
  const selectedRoles = [];
  const groups = [];

  let applicant = "Unknown Applicant";

  let currentGroup = {
    title: "General Questions",
    answers: []
  };

  groups.push(currentGroup);

  // Use question IDs rather than titles so duplicate
  // question names remain distinguishable.
  const responses = new Map();

  response.getItemResponses().forEach(r => {
    responses.set(
      String(r.getItem().getId()),
      r.getResponse()
    );
  });

  form.getItems().forEach(item => {
    const type = item.getType();

    // Preserve the form's original section structure.
    if (type === FormApp.ItemType.PAGE_BREAK) {
      currentGroup = {
        title: item.getTitle() || "Additional Questions",
        answers: []
      };

      groups.push(currentGroup);
      return;
    }

    const rawAnswer = responses.get(
      String(item.getId())
    );

    const answer = formatAnswer_(rawAnswer);

    if (!answer.trim()) {
      return;
    }

    const question = item.getTitle();

    // Identify Discord username.
    if (
      currentGroup === groups[0] &&
      /discord.*(tag|username|name|handle|id)/i.test(question)
    ) {
      applicant = answer.trim();
      return;
    }

    // Identify selected positions from the general section.
    // Role descriptions and selection prompts are replaced
    // with a concise list of positions in the thread.
    if (
      currentGroup === groups[0] &&
      /^apply for the position below/i.test(question.trim())
    ) {
      const values = Array.isArray(rawAnswer)
        ? rawAnswer
        : [rawAnswer];

      let recognized = false;

      values.forEach(value => {
        const normalized = normalize_(value);

        CONFIG.ROLES.forEach(role => {
          if (role.pattern.test(normalized)) {
            recognized = true;

            if (!selectedRoles.some(
              existing => existing.name === role.name
            )) {
              selectedRoles.push(role);
            }
          }
        });
      });

      if (recognized) {
        return;
      }
    }

    // Preserve all other answered questions, including
    // selected RP specializations.
    currentGroup.answers.push({
      question: question,
      answer: answer
    });
  });

  // Identify selected positions whose question
  // sections were skipped by Google Forms.
  const missingSections = selectedRoles.filter(role =>
    !groups.some(group =>
      role.section.test(normalize_(group.title)) &&
      group.answers.length > 0
    )
  ).map(role => role.name);

  return {
    applicant: applicant,
    roles: selectedRoles,
    groups: groups,
    missingSections: missingSections,
    timestamp: Math.floor(
      response.getTimestamp().getTime() / 1000
    )
  };
}


// ─────────────────────────────────────────
// FORMAT DISCORD MESSAGES
// ─────────────────────────────────────────

function buildMessages_(application) {
  const positions = application.roles.length
    ? application.roles.map(r => r.name).join(", ")
    : "No position selected";

  const lines = [
    "# 🌹 Rosehaven Staff Application",
    "",
    "**Applicant:** " +
      escapeMarkdown_(application.applicant),

    "**Positions Applied For:** " + positions,

    "**Submitted:** <t:" +
      application.timestamp + ":F>",
    ""
  ];

  application.groups.forEach(group => {
    // Skip sections without answers.
    if (!group.answers.length) {
      return;
    }

    lines.push(
      "## " + escapeMarkdown_(group.title),
      ""
    );

    group.answers.forEach(entry => {
      lines.push(
        "**" + escapeMarkdown_(entry.question) + "**",
        escapeMarkdown_(entry.answer),
        ""
      );
    });
  });

  if (application.missingSections.length) {
    lines.push(
      "## ⚠️ Missing Application Sections",
      "No answers were submitted for the following " +
      "selected positions:",
      application.missingSections.join(", "),
      ""
    );
  }

  return splitMessages_(lines.join("\n"));
}


function makeThreadName_(application) {
  const positions = application.roles.length
    ? application.roles.map(r => r.name).join(", ")
    : "Unspecified Position";

  return (
    application.applicant + " — " + positions
  )
    .replace(/[\r\n\t]+/g, " ")
    .trim()
    .slice(0, 100);
}


function formatAnswer_(answer) {
  if (answer === null || answer === undefined) {
    return "";
  }

  if (Array.isArray(answer)) {
    return answer.map(formatAnswer_).join(", ");
  }

  return String(answer);
}


function normalize_(value) {
  return String(value)
    .toLowerCase()
    .replace(/æ/g, "ae")
    .trim();
}


function escapeMarkdown_(value) {
  return String(value).replace(
    /([\\`*_~|>#])/g,
    "\\$1"
  );
}


function splitMessages_(text) {
  const result = [];
  const limit = CONFIG.MESSAGE_LIMIT;

  while (text.length > limit) {
    let splitAt = text.lastIndexOf("\n\n", limit);

    if (splitAt < limit / 2) {
      splitAt = text.lastIndexOf("\n", limit);
    }

    if (splitAt < limit / 2) {
      splitAt = text.lastIndexOf(" ", limit);
    }

    if (splitAt < limit / 2) {
      splitAt = limit;
    }

    // Avoid breaking Unicode surrogate pairs.
    if (
      /[\uD800-\uDBFF]/.test(
        text.charAt(splitAt - 1)
      )
    ) {
      splitAt--;
    }

    result.push(text.slice(0, splitAt).trim());
    text = text.slice(splitAt).trimStart();
  }

  if (text.trim()) {
    result.push(text.trim());
  }

  return result;
}


// ─────────────────────────────────────────
// DISCORD WEBHOOK
// ─────────────────────────────────────────

function getWebhook_() {
  const webhook = PropertiesService
    .getScriptProperties()
    .getProperty("STAFF_WEBHOOK_URL");

  if (!webhook) {
    throw new Error(
      "Set DISCORD_WEBHOOK_URL in Script Properties."
    );
  }

  const url = webhook.trim().replace(/\/+$/, "");

  if (
    !/^https:\/\/discord\.com\/api(?:\/v\d+)?\/webhooks\/\d+\/[\w-]+$/
      .test(url)
  ) {
    throw new Error("Invalid Discord webhook URL.");
  }

  return url;
}


function sendWebhook_(webhook, payload, threadId) {
  const url = webhook + "?wait=true" +
    (threadId ? "&thread_id=" + threadId : "");

  payload.username = CONFIG.WEBHOOK_NAME;

  // Suppress automatic link previews.
  payload.flags = 4;

  if (!payload.allowed_mentions) {
    payload.allowed_mentions = {
      parse: []
    };
  }

  for (let attempt = 0; attempt < 5; attempt++) {
    let result;

    try {
      result = UrlFetchApp.fetch(url, {
        method: "post",
        contentType: "application/json",
        payload: JSON.stringify(payload),
        muteHttpExceptions: true
      });
    } catch (error) {
      throw new Error("Discord webhook connection failed.");
    }

    const status = result.getResponseCode();
    const body = result.getContentText();

    if (status >= 200 && status < 300) {
      return body ? JSON.parse(body) : {};
    }

    // Respect Discord rate limits.
    if (status === 429) {
      const retryAfter = JSON.parse(body).retry_after || 1;

      Utilities.sleep(
        Math.ceil(retryAfter * 1000) + 250
      );

      continue;
    }

    throw new Error(
      "Discord webhook returned HTTP " +
      status + ": " + body
    );
  }

  throw new Error("Discord rate limit retries exhausted.");
}


// ─────────────────────────────────────────
// INSTALL AUTOMATION
// ─────────────────────────────────────────

function installTrigger() {
  getWebhook_();

  const form = FormApp.getActiveForm();

  if (!form) {
    throw new Error(
      "Open Apps Script directly from the Google Form."
    );
  }

  // Prevent duplicate submission triggers.
  const triggers = ScriptApp.getProjectTriggers();

  triggers.forEach(trigger => {
    if (
      trigger.getHandlerFunction() === "onApplicationSubmit" &&
      trigger.getTriggerSourceId() === form.getId()
    ) {
      ScriptApp.deleteTrigger(trigger);
    }
  });

  ScriptApp.newTrigger("onApplicationSubmit")
    .forForm(form)
    .onFormSubmit()
    .create();

  console.log("Rosehaven recruitment automation installed.");
}


// ─────────────────────────────────────────
// MANUAL RECOVERY
// ─────────────────────────────────────────

function retryLatestApplication() {
  const form = FormApp.getActiveForm();
  const responses = form.getResponses();

  if (!responses.length) {
    throw new Error("No applications found.");
  }

  responses.sort((a, b) =>
    b.getTimestamp() - a.getTimestamp()
  );

  postApplication_(responses[0], form);
}

return postApplication_(response,form);
}
