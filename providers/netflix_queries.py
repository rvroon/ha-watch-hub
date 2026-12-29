"""Persisted queries of the Netflix website and the variables they need.

Derived from the Kodi add-on plugin.video.netflix, see THIRD_PARTY_NOTICES.md.

The ids are public and the same for everyone. They are fallbacks: the provider
prefers the ids in the scripts the website loads, which change with new builds.
"""

QUERY_IDS = {
    "CarouselPage": "ce5560f4-ec0f-4bf0-b52f-4df8f8d413f4",
    "FetchMoreSections": "f8743514-47ad-4489-a879-6dc8118c067b",
    "useProfilesSummaryQuery": "2d907549-08ae-495b-a2c8-6777d38e9e0f",
}
QUERY_VERSION = 102

# Sent with every query for rows. The queries refuse to run when one is missing.
ROW_VARIABLES = {
    "imageParamsForStandardBoxart": {
        "artworkType": "SDP",
        "dimension": {"width": 342, "height": 192},
        "features": {"enableLockBadgeChecks": True, "fallbackStrategy": "STILL"},
    },
    "imageParamsForStandardBoxartHighRes": {
        "artworkType": "BOXSHOT",
        "dimension": {"width": 426, "height": 607},
        "features": {"fallbackStrategy": "STILL", "suppressTop10Badge": True},
    },
    "imageParamsForPodcastEpisodicStill": {
        "artworkType": "SEGMENT_STILL",
        "dimension": {"width": 342, "height": 192, "scaleStrategy": "COVER"},
        "features": {"graybox": False},
    },
    "imageParamsForPodcastEpisodicStillHighRes": {
        "artworkType": "SEGMENT_STILL",
        "dimension": {"width": 665, "height": 375, "scaleStrategy": "COVER"},
        "features": {"graybox": False},
    },
    "imageParamsForSportClipStill": {
        "artworkType": "SPORTS_CLIP_STILL",
        "dimension": {"width": 342, "height": 192, "scaleStrategy": "COVER"},
        "features": {"graybox": False},
    },
    "imageParamsForSportClipStillHighRes": {
        "artworkType": "SPORTS_CLIP_STILL",
        "dimension": {"width": 665, "height": 375, "scaleStrategy": "COVER"},
        "features": {"graybox": False},
    },
    "imageParamsForPodcastEpisodicLogo": {
        "artworkType": "LOGO_UNBRANDED_HORIZONTAL",
        "dimension": {"width": 600, "height": 160, "scaleStrategy": "CONTAIN"},
        "features": {"tone": "LIGHT"},
    },
    "imageParamsForRankedBoxart": {
        "artworkType": "BOXSHOT",
        "dimension": {"width": 426, "height": 607},
        "features": {"fallbackStrategy": "STILL", "suppressTop10Badge": True},
    },
    "imageParamsForContinueWatchingBoxart": {
        "artworkType": "SDP",
        "dimension": {"width": 342, "height": 192},
        "features": {"fallbackStrategy": "STILL"},
    },
    "imageParamsForContinueWatchingBoxartHighRes": {
        "artworkType": "BOXSHOT",
        "dimension": {"width": 426, "height": 607},
        "features": {"fallbackStrategy": "STILL", "suppressTop10Badge": True},
    },
    "imageParamsForMobileGameBoxart": {
        "artworkType": "APP_ICON",
        "dimension": {"width": 200, "height": 200},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForMobileGameBoxartHighRes": {
        "artworkType": "APP_ICON",
        "dimension": {"width": 400, "height": 400},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForCloudGameBoxart": {
        "artworkType": "SDP",
        "dimension": {"width": 342, "height": 192},
        "features": {"fallbackStrategy": "STILL"},
    },
    "imageParamsForCloudGameBoxartHighRes": {
        "artworkType": "SDP",
        "dimension": {"width": 665, "height": 375},
        "features": {"fallbackStrategy": "STILL"},
    },
    "imageParamsForBillboardLogo": {
        "artworkType": "LOGO_UNBRANDED_STACKED",
        "dimension": {"height": 260, "width": 650},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForBrandLogo": {
        "artworkType": "BRAND_LOGO_SMALL_FLEX",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"height": 30},
        "features": {"graybox": False, "tone": "LIGHT"},
    },
    "imageParamsForAppIcon": {
        "artworkType": "APP_ICON",
        "dimension": {"width": 200, "height": 200},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForHorizontalBillboardBackground": {
        "artworkType": "ECLIPSE_BILLBOARD_REDUX",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"width": 1190, "height": 544},
    },
    "imageParamsForCreatorHubHeaderAvatar": {
        "artworkType": "COLLECTION_AVATAR_CIRCLE",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"width": 200, "height": 200},
    },
    "imageParamsForHubHeaderBackground": {
        "artworkType": "COLLECTION_HUB_HEADER",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"width": 2560, "height": 800},
    },
    "imageParamsForHubHeaderMobileBackground": {
        "artworkType": "MLP_MOBILE_BILLBOARD",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"width": 1280, "height": 720},
    },
    "imageParamsForVerticalBillboardBackground": {
        "artworkType": "VERTICAL_BILLBOARD_PLUS",
        "dimension": {"height": 1000, "width": 640},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForVerticalBackgroundFallback": {
        "artworkType": "ECLIPSE_BOXART_BACKGROUND",
        "formats": ["WEBP", "JPG", "PNG"],
        "dimension": {"width": 500},
    },
    "imageParamsForCharacterCircle": {
        "artworkType": "SQUAREHEADSHOT_1000x1000",
        "dimension": {"width": 200, "height": 200},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForChannel": {
        "artworkType": "CHANNEL_TILE_BACKGROUND",
        "dimension": {"width": 342, "height": 192},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForChannelLogo": {
        "artworkType": "CHANNEL_LOGO_COLOR_CROPPED",
        "dimension": {"height": 44},
        "formats": ["WEBP", "PNG"],
    },
    "imageParamsForEntryPointBackground": {
        "artworkType": "MLP_ENTRY_POINT_BACKGROUND",
        "dimension": {"width": 1024},
        "features": {"fallbackStrategy": "STILL"},
    },
    "imageParamsForEntryPointSectionBackground": {
        "artworkType": "MLP_BACKGROUND_SHARED",
        "dimension": {"width": 3840},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "imageParamsForEntryPointLogo": {
        "artworkType": "LOGO_STACKED_CROPPED",
        "dimension": {"height": 260},
        "formats": ["WEBP", "JPG", "PNG"],
    },
    "fetchHighResCards": True,
    "includeSearchDestinationCards": False,
    "includeEntryPointSectionBackground": False,
    "channelsCardV2Enabled": False,
    "eddEnabled": False,
    "loceEnabled": False,
}
