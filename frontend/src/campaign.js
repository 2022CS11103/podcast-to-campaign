export const FLOW_STEPS = [
  { id: "connect", label: "Connect", path: "/accounts" },
  { id: "campaign", label: "Campaign", path: "/campaign" },
  { id: "strategy", label: "Content plan", path: "/strategy" },
  { id: "processing", label: "Processing", path: "/processing" },
];

export const PROCESSING_STEPS = [
  {
    id: "video",
    label: "Analyzing your podcast",
  },
  {
    id: "transcript",
    label: "Listening for interesting moments",
  },
  {
    id: "highlight",
    label: "Identifying standout clips",
  },
  {
    id: "ranking",
    label: "Finding potential Shorts",
  },
  {
    id: "editing",
    label: "Editing and adapting clips",
  },
  {
    id: "routing",
    label: "Fitting every platform",
  },
  {
    id: "marketing",
    label: "Writing posts for each channel",
  },
  {
    id: "planning",
    label: "Building your 30-day content strategy",
  },
  {
    id: "packaging",
    label: "Packaging the campaign",
  },
];

export const SHOW_TYPES = [
  {
    id: "auto",
    label: "Auto-detect",
    detail: "Not sure? The AI works it out.",
  },
  {
    id: "comedy",
    label: "Comedy / Gaming",
    detail: "Goes to the loudest reactions and laughs first.",
  },
  {
    id: "interview",
    label: "Podcast / Talk",
    detail: "Skips the intro and checks the middle and the ending first.",
  },
];

export const CLIP_KINDS = [
  ["stories", "Personal stories"],
  ["opinions", "Strong opinions"],
  ["tips", "Practical tips"],
  ["facts", "Surprising facts"],
  ["funny", "Funny moments"],
  ["emotional", "Emotional moments"],
  ["debate", "Disagreements"],
];

export const DEFAULT_CAMPAIGN = {
  sourceType: "upload",
  source: "",
  sourceStart: "",
  sourceEnd: "",
  videoOwner: "",
  brandName: "",
  website: "",
  tagline: "",
  endScreenEnabled: false,
  endScreenDuration: 3,
  endScreenTemplate: "logo_name_website",
  endScreenCta: "",
  onScreenCaptionsEnabled: true,
  goal: "Brand awareness",
  audience: "",
  tone: "Professional",
  showType: "auto",
  highlightFocus: "",
  highlightAvoid: "",
  videoAbout: "",
  videoSpeakers: "",
  knownMoments: "",
  clipKinds: [],
  clipLength: "any",
  scanDepth: "quick",
  spokenLanguage: "auto",
  durationDays: 30,
  startDate: new Date().toISOString().slice(0, 10),
};

export const DEFAULT_PLAN = {
  instagram_reels: {
    enabled: true,
    count: 5,
    interval_days: 3,
    purpose: "Build reach",
    suggested: "Up to 3 min",
  },
  youtube_shorts: {
    enabled: true,
    count: 5,
    interval_days: 4,
    purpose: "Grow subscribers",
    suggested: "Up to 3 min",
  },
  linkedin: {
    enabled: true,
    count: 8,
    interval_days: 3,
    purpose: "Build authority",
    suggested: "500–1,200 words",
  },
  twitter: {
    enabled: true,
    count: 12,
    interval_days: 2,
    purpose: "Start conversations",
    suggested: "5–15 posts",
  },
};

export const PLATFORM_META = {
  youtube: { name: "YouTube", detail: "Shorts + long-form", tone: "red" },
  instagram: { name: "Instagram", detail: "Reels + carousels", tone: "pink" },
  linkedin: { name: "LinkedIn", detail: "Authority posts", tone: "blue" },
  twitter: { name: "X", detail: "Threads + replies", tone: "slate" },
};

export const PLAN_PLATFORM_LABELS = {
  instagram_reels: "Instagram Reels",
  youtube_shorts: "YouTube Shorts",
  tiktok: "TikTok",
  linkedin: "LinkedIn",
  twitter: "X",
};

/** The name as the platform writes it. CSS "capitalize" makes "Youtube" and "Linkedin". */
export function platformLabel(platform) {
  const key = String(platform || "");
  return PLAN_PLATFORM_LABELS[key] || PLATFORM_META[key]?.name || key.replaceAll("_", " ");
}

export function count(number, word) {
  const total = Number(number) || 0;
  return `${total} ${word}${total === 1 ? "" : "s"}`;
}

export const CALENDAR_PLATFORMS = {
  youtube_shorts: { short: "YT", label: "YouTube", tone: "red" },
  instagram_reels: { short: "IG", label: "Instagram", tone: "pink" },
  tiktok: { short: "TT", label: "TikTok", tone: "mint" },
  linkedin: { short: "in", label: "LinkedIn", tone: "blue" },
  twitter: { short: "X", label: "X", tone: "slate" },
};
