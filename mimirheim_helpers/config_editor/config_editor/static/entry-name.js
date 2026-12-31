// The name of an entry inside the name of an input, for the scripts of the page.
//
// The name of an input is a path joined with dots. A device can have a dot or
// another special character in its name, which is then escaped as in a URL:
// "rest.a" is "rest%2Ea". The rule is the same as in field_name.py: only letters
// without accents, digits, "_" and "-" stay as they are. The attribute
// data-entry has the escaped name too.
var entryName = {
  encode: function (name) {
    return encodeURIComponent(name).replace(/[.!~*'()]/g, function (character) {
      return "%" + character.charCodeAt(0).toString(16).toUpperCase();
    });
  },
  decode: decodeURIComponent
};
