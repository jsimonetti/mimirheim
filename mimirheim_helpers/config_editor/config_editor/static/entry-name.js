// The name or number of an entry inside the name of an input, for the scripts of the page.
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
  decode: decodeURIComponent,

  // Returns the number for a new row at the end of a list. The rows are saved in
  // the order of their numbers. The number of rows is not a free number after a
  // row was removed, and of two rows with the same number only one is saved.
  nextNumber: function (numbers) {
    return String(Math.max.apply(null, [-1].concat(numbers.map(Number))) + 1);
  }
};
