function appealHandler_(event){
/**
 * ROSEHAVEN BAN APPEAL FORM → DISCORD FORUM
 *
 * Each Google Form submission creates a new forum post.
 *
 * FORUM:
 *   1535190497906139207
 *
 * TAGS:
 *   Every appeal:
 *     Pending Completion
 *     1535190551341568032
 *
 *   Regular, paid, and bot/spam false-positive appeals:
 *     Staff Ban Appeal
 *     1535190589048492033
 *
 *   Staff-misconduct / Union appeals:
 *     Union Ban Appeal
 *     1535190618333126726
 *
 * FORUM TITLE:
 *   Ban Appeal — Username — User ID — Route — Date
 *
 * Email-address fields are excluded.
 */

const CONFIG = {
  FORM_ID:
    "19J3WlAJX6S9atB0wX4qtURYLyhY1dTMNIKCG705rb9E",

  WEBHOOK_URL:
    PropertiesService.getScriptProperties().getProperty("APPEAL_WEBHOOK_URL"),

  FORUM_CHANNEL_ID:
    "1535190497906139207",

  TAGS: {
    PENDING_COMPLETION:
      "1535190551341568032",

    STAFF_BAN_APPEAL:
      "1535190589048492033",

    UNION_BAN_APPEAL:
      "1535190618333126726"
  },

  ROLES: {
    GENERAL_APPEAL:
      "716098913337213039",

    UNION:
      "829562115194880051"
  },

  WEBHOOK_NAME:
    "Rosehaven Ban Appeals",

  AVATAR_URL: "",

  EMBED_TITLE:
    "New Ban Appeal Response",

  EMBED_COLOR:
    0x9b1c31,

  ROUTING_QUESTION_TITLE:
    "On what grounds are you appealing?",

  EMAIL_QUESTION_TITLES: [
    "Email",
    "Email address",
    "E-mail",
    "E-mail address",
    "Your email",
    "Your email address",
    "What is your email?",
    "What is your email address?",
    "What's your email?",
    "What's your email address?",
    "Respondent email",
    "Contact email",
    "Contact email address"
  ],

  POLL: {
    ENABLED: true,

    QUESTION:
      "How should this ban appeal be resolved?",

    EXPLANATION:
      "# Ban Appeal Vote\n" +
      "**This poll will remain open for 7 days.**\n\n" +
      "1. **Appeal Approved:** This person seems sufficiently repentant.\n" +
      "2. **Appeal Rejected:** Re-appeal after half of the most recent ban duration has passed.\n" +
      "3. **Abstain:** Defer to Union Representatives.\n" +
      "4. **Abstain:** Defer to Management.",

    ANSWERS: [
      "Approved — Sufficiently repentant",
      "Rejected — Re-appeal at halfway point",
      "Abstain — Union Representatives",
      "Abstain — Management"
    ],

    DURATION_HOURS:
      168,

    ALLOW_MULTISELECT:
      false
  }
};


const ROUTE = {
  REGULAR:
    "regular",

  STAFF_MISCONDUCT:
    "staff_misconduct",

  BOT_OR_SPAM:
    "bot_or_spam",

  PAID_APPEAL:
    "paid_appeal",

  UNKNOWN:
    "unknown"
};


/**
 * Run this function once after installing or replacing the script.
 */
function installFormSubmitTrigger() {
  validateConfiguration_();
  verifyWebhookDestination_();

  const form =
    FormApp.openById(CONFIG.FORM_ID);

  const handlerName =
    "onFormSubmit";

  ScriptApp.getProjectTriggers()
    .filter(function(trigger) {
      return (
        trigger.getHandlerFunction() ===
        handlerName
      );
    })
    .forEach(function(trigger) {
      ScriptApp.deleteTrigger(trigger);
    });

  ScriptApp.newTrigger(handlerName)
    .forForm(form)
    .onFormSubmit()
    .create();

  console.log(
    'Form submission trigger installed for "' +
      form.getTitle() +
      '".'
  );
}


/**
 * Runs automatically whenever the form is submitted.
 *
 * Do not run this function manually.
 */
function onFormSubmit(event) {
  validateConfiguration_();

  if (!event || !event.response) {
    throw new Error(
      "No form-submission event was supplied. " +
      "Run installFormSubmitTrigger() once, then submit the actual form."
    );
  }

  const response =
    event.response;

  const formTitle =
    event.source &&
    typeof event.source.getTitle === "function"
      ? event.source.getTitle()
      : "Ban Appeal";

  const submittedAt =
    response.getTimestamp() ||
    new Date();

  const responseRecords =
    collectResponseRecords_(
      response.getItemResponses()
    );

  const selectedRoute =
    determineAppealRoute_(
      responseRecords
    );

  const submittedUsername =
    event.verifiedUsername || findSubmittedDiscordUsername_(
      responseRecords
    );

  const submittedUserId =
    event.verifiedId || findSubmittedDiscordUserId_(
      responseRecords
    );

  const answerFields =
    createAnswerFields_(
      responseRecords
    );

  const embeds =
    createResponseEmbeds_(
      answerFields,
      formTitle,
      submittedAt,
      selectedRoute
    );

  const rolesToPing =
    getRolesForRoute_(
      selectedRoute
    );

  const appliedTags =
    getTagsForRoute_(
      selectedRoute
    );

  const threadName =
    createThreadName_(
      selectedRoute,
      submittedUsername,
      submittedUserId,
      submittedAt
    );

  /**
   * Create the forum post using the first response embed.
   */
  const initialPayload =
    createBasePayload_(
      rolesToPing
    );

  initialPayload.thread_name =
    threadName;

  initialPayload.applied_tags =
    appliedTags;

  if (rolesToPing.length > 0) {
    initialPayload.content =
      rolesToPing
        .map(function(roleId) {
          return "<@&" + roleId + ">";
        })
        .join(" ");
  }

  initialPayload.embeds = [
    embeds[0]
  ];

  const forumThreadId =
    createForumPost_(
      initialPayload
    );

  /**
   * Send any additional response embeds into the new forum post.
   */
  for (
    let index = 1;
    index < embeds.length;
    index++
  ) {
    const additionalPayload =
      createBasePayload_([]);

    additionalPayload.embeds = [
      embeds[index]
    ];

    postToThread_(
      forumThreadId,
      additionalPayload
    );
  }

  sendRouteFollowUp_(
    forumThreadId,
    selectedRoute,
    submittedUserId
  );
}


/**
 * Creates the initial forum post and returns its thread ID.
 */
function createForumPost_(payload) {
  const responseBody =
    executeWebhook_(
      payload,
      null
    );

  let createdMessage;

  try {
    createdMessage =
      JSON.parse(responseBody);
  } catch (error) {
    throw new Error(
      "Discord created the forum post but returned an unreadable response: " +
      responseBody
    );
  }

  const forumThreadId =
    createdMessage.channel_id;

  if (
    !forumThreadId ||
    !/^\d+$/.test(
      String(forumThreadId)
    )
  ) {
    throw new Error(
      "Discord did not return the ID of the newly created forum post."
    );
  }

  return String(forumThreadId);
}


/**
 * Sends a follow-up message into an existing forum post.
 */
function postToThread_(
  forumThreadId,
  payload
) {
  return executeWebhook_(
    payload,
    forumThreadId
  );
}


/**
 * Sends the appropriate follow-up for the selected appeal route.
 */
function sendRouteFollowUp_(
  forumThreadId,
  selectedRoute,
  submittedUserId
) {
  switch (selectedRoute) {
    case ROUTE.STAFF_MISCONDUCT:
      sendStaffMisconductInstructions_(
        forumThreadId
      );
      return;

    case ROUTE.BOT_OR_SPAM:
      sendBotOrSpamInstructions_(
        forumThreadId,
        submittedUserId
      );
      return;

    case ROUTE.PAID_APPEAL:
      sendPaidAppealNotice_(
        forumThreadId
      );

      sendAppealPoll_(
        forumThreadId
      );
      return;

    case ROUTE.REGULAR:
      sendAppealPoll_(
        forumThreadId
      );
      return;

    default:
      sendUnknownRouteNotice_(
        forumThreadId
      );
  }
}


/**
 * Staff-misconduct / Union appeal instructions.
 *
 * The Union role is already pinged in the initial forum post.
 */
function sendStaffMisconductInstructions_(
  forumThreadId
) {
  const payload =
    createBasePayload_([]);

  payload.content =
    "# Use the ✊ reaction if you would like to pick up this case. " +
    "Otherwise, **__use the __** 🤝 **__reaction to assign someone " +
    "by the work rotation__**.";

  postToThread_(
    forumThreadId,
    payload
  );
}


/**
 * Bot/spam false-positive instructions.
 */
function sendBotOrSpamInstructions_(
  forumThreadId,
  submittedUserId
) {
  const payload =
    createBasePayload_([]);

  if (!submittedUserId) {
    payload.content =
      "# Possible Bot or Spam False Positive\n" +
      "The script could not identify the submitted Discord user ID. " +
      "Review the appeal response before using the moderation commands.";

    postToThread_(
      forumThreadId,
      payload
    );

    return;
  }

  payload.content =
    "# Possible Bot or Spam False Positive\n" +
    "Verify that the user does not have active moderation documentation with:\n" +
    "```text\n" +
    "-mod search " +
    submittedUserId +
    "\n" +
    "```\n" +
    "If the ban was automatic through common spam-name patterns, use:\n" +
    "```text\n" +
    "-mod bypass add " +
    submittedUserId +
    "\n" +
    "```\n" +
    "For an incorrect staff-decision ban, use:\n" +
    "```text\n" +
    "-unban " +
    submittedUserId +
    " false spam alarm.\n" +
    "```";

  postToThread_(
    forumThreadId,
    payload
  );
}


/**
 * Paid-appeal warning.
 *
 * The Union role is already pinged in the initial forum post.
 */
function sendPaidAppealNotice_(
  forumThreadId
) {
  const payload =
    createBasePayload_([]);

  payload.content =
    "# Paid Appeal Review\n" +
    "Union Representatives should remain vigilant to ensure that " +
    "paid appeal requests do not become bribes for entry.";

  postToThread_(
    forumThreadId,
    payload
  );
}


/**
 * Posts the seven-day native Discord poll.
 */
function sendAppealPoll_(
  forumThreadId
) {
  if (!CONFIG.POLL.ENABLED) {
    return;
  }

  const payload =
    createBasePayload_([]);

  payload.content =
    CONFIG.POLL.EXPLANATION;

  payload.poll =
    createPoll_();

  postToThread_(
    forumThreadId,
    payload
  );
}


/**
 * Posts a warning if the appeal route cannot be identified.
 */
function sendUnknownRouteNotice_(
  forumThreadId
) {
  const payload =
    createBasePayload_([]);

  payload.content =
    "# Appeal Route Not Recognized\n" +
    "The appeal was forwarded, but the selected appeal route could not " +
    "be identified. Review the submitted answers manually.";

  postToThread_(
    forumThreadId,
    payload
  );
}


/**
 * Returns the forum tags for the selected route.
 *
 * Every appeal gets Pending Completion.
 *
 * Staff-misconduct / Union appeals:
 *   Pending Completion + Union Ban Appeal
 *
 * Regular, paid, and bot/spam appeals:
 *   Pending Completion + Staff Ban Appeal
 *
 * Unknown routes receive only Pending Completion.
 */
function getTagsForRoute_(
  selectedRoute
) {
  const tags = [
    CONFIG.TAGS.PENDING_COMPLETION
  ];

  switch (selectedRoute) {
    case ROUTE.STAFF_MISCONDUCT:
      tags.push(
        CONFIG.TAGS.UNION_BAN_APPEAL
      );
      break;

    case ROUTE.REGULAR:
    case ROUTE.PAID_APPEAL:
    case ROUTE.BOT_OR_SPAM:
      tags.push(
        CONFIG.TAGS.STAFF_BAN_APPEAL
      );
      break;

    case ROUTE.UNKNOWN:
    default:
      break;
  }

  return Array.from(
    new Set(tags)
  );
}


/**
 * Returns the role pings for the selected route.
 */
function getRolesForRoute_(
  selectedRoute
) {
  switch (selectedRoute) {
    case ROUTE.STAFF_MISCONDUCT:
      return [
        CONFIG.ROLES.UNION
      ];

    case ROUTE.PAID_APPEAL:
      return [
        CONFIG.ROLES.GENERAL_APPEAL,
        CONFIG.ROLES.UNION
      ];

    case ROUTE.REGULAR:
    case ROUTE.BOT_OR_SPAM:
    case ROUTE.UNKNOWN:
    default:
      return [
        CONFIG.ROLES.GENERAL_APPEAL
      ];
  }
}


/**
 * Creates the forum-post title.
 *
 * Format:
 * Ban Appeal — Username — User ID — Route — Date
 */
function createThreadName_(
  selectedRoute,
  submittedUsername,
  submittedUserId,
  submittedAt
) {
  const routeLabel =
    getRouteLabel_(
      selectedRoute
    );

  const usernameLabel =
    cleanThreadNamePart_(
      submittedUsername ||
      "Unknown Username"
    );

  const userIdLabel =
    cleanThreadNamePart_(
      submittedUserId ||
      "Unknown User ID"
    );

  const dateLabel =
    Utilities.formatDate(
      submittedAt,
      Session.getScriptTimeZone(),
      "yyyy-MM-dd"
    );

  return truncateUnicodeText_(
    "Ban Appeal — " +
      usernameLabel +
      " — " +
      userIdLabel +
      " — " +
      routeLabel +
      " — " +
      dateLabel,
    100
  );
}


/**
 * Finds the submitted Discord username.
 */
function findSubmittedDiscordUsername_(
  responseRecords
) {
  let usernameRecord =
    responseRecords.find(
      function(record) {
        const title =
          record.normalizedTitle;

        return (
          title.includes("discord") &&
          (
            title.includes("username") ||
            title.includes("user name")
          )
        );
      }
    );

  if (!usernameRecord) {
    usernameRecord =
      responseRecords.find(
        function(record) {
          const title =
            record.normalizedTitle;

          return (
            title === "username" ||
            title === "user name" ||
            title.includes(
              "your username"
            )
          );
        }
      );
  }

  if (!usernameRecord) {
    return null;
  }

  const username =
    String(
      usernameRecord.answerText ||
      ""
    )
      .replace(/[\r\n\t]+/g, " ")
      .replace(/\s+/g, " ")
      .replace(/^@+/, "")
      .trim();

  if (
    !username ||
    username === "—"
  ) {
    return null;
  }

  return username;
}


/**
 * Finds the submitted Discord user ID.
 */
function findSubmittedDiscordUserId_(
  responseRecords
) {
  const likelyIdRecord =
    responseRecords.find(
      function(record) {
        const title =
          record.normalizedTitle;

        return (
          (
            title.includes("discord") &&
            title.includes("id")
          ) ||
          title === "user id" ||
          title.includes(
            "discord user id"
          ) ||
          title.includes(
            "your user id"
          )
        );
      }
    );

  if (likelyIdRecord) {
    const extractedId =
      extractDiscordId_(
        likelyIdRecord.answerText
      );

    if (extractedId) {
      return extractedId;
    }
  }

  for (
    let index = 0;
    index < responseRecords.length;
    index++
  ) {
    const extractedId =
      extractDiscordId_(
        responseRecords[index]
          .answerText
      );

    if (extractedId) {
      return extractedId;
    }
  }

  return null;
}


/**
 * Extracts a Discord snowflake from submitted text.
 */
function extractDiscordId_(value) {
  const text =
    String(value || "").trim();

  const exactMatch =
    text.match(
      /^(?:<@!?)?(\d{17,20})>?$/
    );

  if (exactMatch) {
    return exactMatch[1];
  }

  const containedMatch =
    text.match(
      /(?:^|\D)(\d{17,20})(?:\D|$)/
    );

  return containedMatch
    ? containedMatch[1]
    : null;
}


/**
 * Collects all form question titles and answers.
 */
function collectResponseRecords_(
  itemResponses
) {
  return itemResponses.map(
    function(itemResponse, index) {
      const item =
        itemResponse.getItem();

      const title =
        item &&
        typeof item.getTitle === "function"
          ? item.getTitle().trim()
          : "Question " +
            (index + 1);

      const rawAnswer =
        itemResponse.getResponse();

      return {
        title:
          title,

        normalizedTitle:
          normalizeText_(title),

        rawAnswer:
          rawAnswer,

        answerText:
          responseToText_(
            rawAnswer
          )
      };
    }
  );
}


/**
 * Determines which appeal route was selected.
 */
function determineAppealRoute_(
  responseRecords
) {
  const normalizedRoutingTitle =
    normalizeText_(
      CONFIG.ROUTING_QUESTION_TITLE
    );

  let routingRecord =
    responseRecords.find(
      function(record) {
        return (
          record.normalizedTitle ===
          normalizedRoutingTitle
        );
      }
    );

  if (!routingRecord) {
    routingRecord =
      responseRecords.find(
        function(record) {
          const title =
            record.normalizedTitle;

          return (
            (
              title.includes("grounds") &&
              title.includes("appeal")
            ) ||
            (
              title.includes("following") &&
              title.includes("appeal")
            ) ||
            (
              title.includes("reason") &&
              title.includes("appeal")
            )
          );
        }
      );
  }

  const routeAnswer =
    routingRecord
      ? normalizeText_(
          routingRecord.answerText
        )
      : normalizeText_(
          responseRecords
            .map(function(record) {
              return record.answerText;
            })
            .join(" ")
        );

  if (
    routeAnswer.includes(
      "staff misconduct"
    ) ||
    routeAnswer.includes(
      "users union appeal"
    ) ||
    routeAnswer.includes(
      "user s union appeal"
    ) ||
    (
      routeAnswer.includes("union") &&
      routeAnswer.includes("misconduct")
    )
  ) {
    return ROUTE.STAFF_MISCONDUCT;
  }

  if (
    routeAnswer.includes(
      "mistakenly assumed"
    ) ||
    routeAnswer.includes(
      "incorrectly assumed"
    ) ||
    routeAnswer.includes(
      "bot or spam"
    ) ||
    routeAnswer.includes(
      "spam account"
    ) ||
    (
      routeAnswer.includes("bot") &&
      routeAnswer.includes("spam")
    )
  ) {
    return ROUTE.BOT_OR_SPAM;
  }

  if (
    routeAnswer.includes(
      "appeal fee"
    ) ||
    routeAnswer.includes(
      "willing to pay"
    ) ||
    routeAnswer.includes(
      "unable or unwilling to wait"
    ) ||
    routeAnswer.includes(
      "paid appeal"
    )
  ) {
    return ROUTE.PAID_APPEAL;
  }

  if (
    routeAnswer.includes(
      "appeal date has passed"
    ) ||
    routeAnswer.includes(
      "date has passed"
    ) ||
    routeAnswer.includes(
      "bettered myself"
    ) ||
    routeAnswer.includes(
      "sufficiently repentant"
    )
  ) {
    return ROUTE.REGULAR;
  }

  return ROUTE.UNKNOWN;
}


/**
 * Converts all non-email answers into Discord embed fields.
 */
function createAnswerFields_(
  responseRecords
) {
  const fields = [];

  responseRecords.forEach(
    function(record) {
      if (
        isEmailQuestion_(
          record.title
        )
      ) {
        return;
      }

      const answerChunks =
        splitUnicodeText_(
          record.answerText,
          1024
        );

      answerChunks.forEach(
        function(chunk, index) {
          let fieldName =
            record.title;

          if (
            answerChunks.length > 1
          ) {
            fieldName +=
              " — Part " +
              (index + 1) +
              " of " +
              answerChunks.length;
          }

          fields.push({
            name:
              truncateUnicodeText_(
                fieldName,
                256
              ),

            value:
              chunk || "—",

            inline:
              false
          });
        }
      );
    }
  );

  return fields;
}


/**
 * Groups form responses into Discord-compliant embeds.
 *
 * The submission date is displayed as:
 * August 7, 2026 at 2:44 AM
 *
 * This avoids Discord's native "Today at..." timestamp format.
 */
function createResponseEmbeds_(
  fields,
  formTitle,
  submittedAt,
  selectedRoute
) {
  const fieldGroups = [];

  let currentGroup = [];
  let currentCharacterCount = 0;

  const maximumFieldCharacters =
    5000;

  fields.forEach(
    function(field) {
      const fieldCharacterCount =
        unicodeLength_(field.name) +
        unicodeLength_(field.value);

      const groupIsFull =
        currentGroup.length >= 25;

      const groupWouldBeTooLong =
        currentGroup.length > 0 &&
        currentCharacterCount +
          fieldCharacterCount >
          maximumFieldCharacters;

      if (
        groupIsFull ||
        groupWouldBeTooLong
      ) {
        fieldGroups.push(
          currentGroup
        );

        currentGroup = [];
        currentCharacterCount = 0;
      }

      currentGroup.push(field);

      currentCharacterCount +=
        fieldCharacterCount;
    }
  );

  if (currentGroup.length > 0) {
    fieldGroups.push(
      currentGroup
    );
  }

  if (fieldGroups.length === 0) {
    fieldGroups.push([]);
  }

  const routeLabel =
    getRouteLabel_(
      selectedRoute
    );

  const submittedDateTime =
    Utilities.formatDate(
      submittedAt,
      Session.getScriptTimeZone(),
      "MMMM d, yyyy 'at' h:mm a"
    );

  return fieldGroups.map(
    function(group, index) {
      const pageNumber =
        index + 1;

      const totalPages =
        fieldGroups.length;

      const pageSuffix =
        totalPages > 1
          ? " — " +
            pageNumber +
            "/" +
            totalPages
          : "";

      const embed = {
        title:
          truncateUnicodeText_(
            CONFIG.EMBED_TITLE +
              pageSuffix,
            256
          ),

        color:
          CONFIG.EMBED_COLOR,

        footer: {
          text:
            truncateUnicodeText_(
              formTitle +
                " • Submitted " +
                submittedDateTime +
                " • Route: " +
                routeLabel +
                (
                  totalPages > 1
                    ? " • Page " +
                      pageNumber +
                      " of " +
                      totalPages
                    : ""
                ),
              2048
            )
        }
      };

      if (group.length > 0) {
        embed.fields =
          group;
      } else {
        embed.description =
          "The form was submitted, but no non-email answers were available.";
      }

      return embed;
    }
  );
}


/**
 * Returns a readable route label.
 */
function getRouteLabel_(
  selectedRoute
) {
  switch (selectedRoute) {
    case ROUTE.REGULAR:
      return "Appeal Date Passed";

    case ROUTE.STAFF_MISCONDUCT:
      return "Union Appeal";

    case ROUTE.BOT_OR_SPAM:
      return "Incorrect Bot or Spam Ban";

    case ROUTE.PAID_APPEAL:
      return "Paid Appeal";

    default:
      return "Unrecognized Route";
  }
}


/**
 * Creates the seven-day native Discord poll.
 */
function createPoll_() {
  const pollQuestion =
    truncateUnicodeText_(
      String(
        CONFIG.POLL.QUESTION ||
        ""
      ).trim(),
      300
    );

  const pollAnswers =
    CONFIG.POLL.ANSWERS
      .map(function(answer) {
        return String(
          answer || ""
        ).trim();
      })
      .filter(function(answer) {
        return answer.length > 0;
      })
      .slice(0, 10);

  if (!pollQuestion) {
    throw new Error(
      "CONFIG.POLL.QUESTION cannot be blank."
    );
  }

  if (pollAnswers.length < 2) {
    throw new Error(
      "CONFIG.POLL.ANSWERS must contain at least two answers."
    );
  }

  return {
    question: {
      text:
        pollQuestion
    },

    answers:
      pollAnswers.map(
        function(answer) {
          return {
            poll_media: {
              text:
                truncateUnicodeText_(
                  answer,
                  55
                )
            }
          };
        }
      ),

    duration:
      CONFIG.POLL.DURATION_HOURS,

    allow_multiselect:
      Boolean(
        CONFIG.POLL
          .ALLOW_MULTISELECT
      ),

    layout_type:
      1
  };
}


/**
 * Creates shared webhook payload properties.
 *
 * Only explicitly supplied role IDs may be mentioned.
 */
function createBasePayload_(
  allowedRoleIds
) {
  const uniqueRoleIds =
    Array.from(
      new Set(
        allowedRoleIds || []
      )
    );

  const payload = {
    username:
      CONFIG.WEBHOOK_NAME,

    allowed_mentions: {
      parse: [],
      roles:
        uniqueRoleIds,
      users: [],
      replied_user:
        false
    }
  };

  if (CONFIG.AVATAR_URL) {
    payload.avatar_url =
      CONFIG.AVATAR_URL;
  }

  return payload;
}


/**
 * Executes the Discord webhook.
 *
 * When forumThreadId is null, the payload creates a new forum post.
 *
 * When forumThreadId is supplied, the payload posts inside that
 * existing forum post.
 */
function executeWebhook_(
  payload,
  forumThreadId
) {
  const queryParameters = [
    "wait=true"
  ];

  if (forumThreadId) {
    queryParameters.push(
      "thread_id=" +
      encodeURIComponent(
        forumThreadId
      )
    );
  }

  const separator =
    CONFIG.WEBHOOK_URL
      .indexOf("?") === -1
      ? "?"
      : "&";

  const requestUrl =
    CONFIG.WEBHOOK_URL +
    separator +
    queryParameters.join("&");

  const maximumAttempts =
    4;

  for (
    let attempt = 1;
    attempt <= maximumAttempts;
    attempt++
  ) {
    const response =
      UrlFetchApp.fetch(
        requestUrl,
        {
          method:
            "post",

          contentType:
            "application/json",

          payload:
            JSON.stringify(payload),

          muteHttpExceptions:
            true
        }
      );

    const statusCode =
      response.getResponseCode();

    const responseBody =
      response.getContentText();

    if (
      statusCode >= 200 &&
      statusCode < 300
    ) {
      return responseBody;
    }

    if (
      statusCode === 429 &&
      attempt < maximumAttempts
    ) {
      Utilities.sleep(
        getDiscordRetryDelay_(
          responseBody
        )
      );

      continue;
    }

    if (
      statusCode >= 500 &&
      statusCode < 600 &&
      attempt < maximumAttempts
    ) {
      Utilities.sleep(
        attempt * 1500
      );

      continue;
    }

    throw new Error(
      "Discord webhook failed with HTTP " +
      statusCode +
      ": " +
      responseBody
    );
  }

  throw new Error(
    "Discord webhook failed after repeated attempts."
  );
}


/**
 * Confirms that the webhook belongs to the configured forum channel.
 */
function verifyWebhookDestination_() {
  const response =
    UrlFetchApp.fetch(
      CONFIG.WEBHOOK_URL,
      {
        method:
          "get",

        muteHttpExceptions:
          true
      }
    );

  const statusCode =
    response.getResponseCode();

  const responseBody =
    response.getContentText();

  if (
    statusCode < 200 ||
    statusCode >= 300
  ) {
    throw new Error(
      "The Discord webhook could not be read. HTTP " +
      statusCode +
      ": " +
      responseBody
    );
  }

  let webhookData;

  try {
    webhookData =
      JSON.parse(responseBody);
  } catch (error) {
    throw new Error(
      "Discord returned invalid webhook metadata."
    );
  }

  if (
    String(
      webhookData.channel_id
    ) !==
    CONFIG.FORUM_CHANNEL_ID
  ) {
    throw new Error(
      "The configured webhook belongs to channel " +
      webhookData.channel_id +
      ", not forum channel " +
      CONFIG.FORUM_CHANNEL_ID +
      ". Move the webhook to the forum channel or replace WEBHOOK_URL."
    );
  }
}


/**
 * Parses Discord's rate-limit response.
 */
function getDiscordRetryDelay_(
  responseBody
) {
  let delayMilliseconds =
    2000;

  try {
    const parsedBody =
      JSON.parse(responseBody);

    if (
      parsedBody &&
      parsedBody.retry_after !==
        undefined
    ) {
      const retryAfter =
        Number(
          parsedBody.retry_after
        );

      if (
        Number.isFinite(
          retryAfter
        )
      ) {
        delayMilliseconds =
          Math.ceil(
            retryAfter * 1000
          );
      }
    }
  } catch (error) {
    console.warn(
      "Could not parse Discord rate-limit response."
    );
  }

  return Math.max(
    1000,
    Math.min(
      delayMilliseconds,
      60000
    )
  );
}


/**
 * Determines whether a question specifically asks for an email
 * address.
 *
 * Google's automatically collected respondent email is never read.
 */
function isEmailQuestion_(
  questionTitle
) {
  const normalizedTitle =
    normalizeText_(
      questionTitle
    );

  const excludedTitles =
    CONFIG.EMAIL_QUESTION_TITLES.map(
      normalizeText_
    );

  if (
    excludedTitles.includes(
      normalizedTitle
    )
  ) {
    return true;
  }

  return /^(?:please (?:provide|enter) )?(?:(?:what is|whats) )?(?:your |respondent |contact )?e mail(?: address)?$/.test(
    normalizedTitle
  );
}


/**
 * Converts a Google Forms response into readable text.
 */
function responseToText_(value) {
  if (
    value === null ||
    value === undefined ||
    value === ""
  ) {
    return "—";
  }

  if (value instanceof Date) {
    return value.toISOString();
  }

  if (Array.isArray(value)) {
    if (value.length === 0) {
      return "—";
    }

    return value
      .map(function(item) {
        return (
          "• " +
          primitiveToText_(
            item
          )
        );
      })
      .join("\n");
  }

  return primitiveToText_(
    value
  );
}


/**
 * Converts one response value into text.
 */
function primitiveToText_(
  value
) {
  if (
    value === null ||
    value === undefined ||
    value === ""
  ) {
    return "—";
  }

  if (value instanceof Date) {
    return value.toISOString();
  }

  if (
    typeof value ===
    "object"
  ) {
    try {
      return JSON.stringify(
        value,
        null,
        2
      );
    } catch (error) {
      return String(value);
    }
  }

  return String(value);
}


/**
 * Normalizes text for route and title comparisons.
 */
function normalizeText_(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[’']/g, "")
    .replace(
      /[^a-z0-9]+/g,
      " "
    )
    .trim();
}


/**
 * Removes line breaks and excessive spacing from title components.
 */
function cleanThreadNamePart_(value) {
  return String(value || "")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}


/**
 * Splits text without cutting Unicode characters.
 */
function splitUnicodeText_(
  value,
  maximumLength
) {
  const characters =
    Array.from(
      String(value)
    );

  const chunks = [];

  for (
    let index = 0;
    index < characters.length;
    index += maximumLength
  ) {
    chunks.push(
      characters
        .slice(
          index,
          index + maximumLength
        )
        .join("")
    );
  }

  return chunks.length > 0
    ? chunks
    : ["—"];
}


/**
 * Truncates Unicode text where Discord imposes a fixed maximum.
 */
function truncateUnicodeText_(
  value,
  maximumLength
) {
  const characters =
    Array.from(
      String(value)
    );

  if (
    characters.length <=
    maximumLength
  ) {
    return characters.join("");
  }

  return (
    characters
      .slice(
        0,
        maximumLength - 1
      )
      .join("") +
    "…"
  );
}


/**
 * Counts Unicode characters.
 */
function unicodeLength_(value) {
  return Array.from(
    String(value)
  ).length;
}


/**
 * Creates a test forum post without pinging any roles.
 *
 * Test post receives:
 *   Pending Completion
 *   Staff Ban Appeal
 */
function testForumPost() {
  validateConfiguration_();
  verifyWebhookDestination_();

  const now =
    new Date();

  const payload =
    createBasePayload_([]);

  payload.thread_name =
    truncateUnicodeText_(
      "Ban Appeal — Test User — Forum Test — " +
      Utilities.formatDate(
        now,
        Session.getScriptTimeZone(),
        "yyyy-MM-dd HH:mm"
      ),
      100
    );

  payload.applied_tags = [
    CONFIG.TAGS.PENDING_COMPLETION,
    CONFIG.TAGS.STAFF_BAN_APPEAL
  ];

  payload.content =
    "# Ban Appeal Forum Test\n" +
    "The webhook successfully created a tagged forum post.";

  const forumThreadId =
    createForumPost_(
      payload
    );

  const followUp =
    createBasePayload_([]);

  followUp.content =
    "Follow-up messages can also be sent inside this forum post.";

  postToThread_(
    forumThreadId,
    followUp
  );

  console.log(
    "Test forum post created in thread " +
    forumThreadId +
    "."
  );
}


/**
 * Validates the configured IDs and poll settings.
 */
function validateConfiguration_() {
  if (
    !CONFIG.WEBHOOK_URL ||
    CONFIG.WEBHOOK_URL.indexOf(
      "https://discord.com/api/webhooks/"
    ) !== 0
  ) {
    throw new Error(
      "CONFIG.WEBHOOK_URL is missing or invalid."
    );
  }

  const requiredIds = {
    FORUM_CHANNEL_ID:
      CONFIG.FORUM_CHANNEL_ID,

    PENDING_COMPLETION_TAG_ID:
      CONFIG.TAGS.PENDING_COMPLETION,

    STAFF_BAN_APPEAL_TAG_ID:
      CONFIG.TAGS.STAFF_BAN_APPEAL,

    UNION_BAN_APPEAL_TAG_ID:
      CONFIG.TAGS.UNION_BAN_APPEAL,

    GENERAL_APPEAL_ROLE_ID:
      CONFIG.ROLES.GENERAL_APPEAL,

    UNION_ROLE_ID:
      CONFIG.ROLES.UNION
  };

  Object.keys(
    requiredIds
  ).forEach(function(name) {
    if (
      !/^\d+$/.test(
        requiredIds[name]
      )
    ) {
      throw new Error(
        name +
        " must be a valid Discord ID."
      );
    }
  });

  if (!CONFIG.FORM_ID) {
    throw new Error(
      "CONFIG.FORM_ID has not been configured."
    );
  }

  if (
    CONFIG.POLL.DURATION_HOURS !==
    168
  ) {
    throw new Error(
      "The appeal poll must run for exactly 168 hours."
    );
  }
}
return onFormSubmit(event);
}
