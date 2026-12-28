/**
 * What monitoring may know of a web address. Searches, signed links and the set-password token
 * sit after the ? or #. A chat's own address holds its customer: their email or phone number for
 * email and WhatsApp. Error messages can quote either.
 */
export const bare = (text: string): string =>
  text
    .replace(/(https?:\/\/[^\s?#"']+)[?#][^\s"')]*/g, '$1')
    .replace(/(\/api\/(?:inbox\/threads|exports\/transcript)\/)(?!bulk\b)[^/\s?#"')]+/g, '$1{chat}')
    .replace(/\b(email|wa|tg|web)(?::|%3A)(?!\/\/)[^\s/?#"')]+/gi, '$1:{chat}')
    .replace(/[\w.+-]+(?:@|%40)[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/gi, '{email}');
