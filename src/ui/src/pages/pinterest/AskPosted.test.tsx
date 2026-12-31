import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { reviewPin } from "../../test/pinterest";
import { AskPosted } from "./AskPosted";

/** Whether the server can do without the pin's address (Pinterest API interactions, *Post now*). */

const why = "Pinterest has more than one pin it could be";
const field = () => screen.getByLabelText("The pin's address on Pinterest");
const confirm = () => screen.getByRole("button", { name: "It's on Pinterest" });

it("needs the address of a posted pin before it can be confirmed", () => {
  render(
    <AskPosted
      pin={reviewPin({ id: "p1", status: "posted", state: "uncertain", ask_posted: why })}
    />,
  );

  expect(field()).toHaveAttribute("placeholder", "https://www.pinterest.com/pin/…/");
  expect(confirm()).toBeDisabled();
  fireEvent.change(field(), { target: { value: "  " } });
  expect(confirm()).toBeDisabled();
  fireEvent.change(field(), { target: { value: "https://www.pinterest.com/pin/102/" } });
  expect(confirm()).toBeEnabled();
});

it("takes an approved pin's confirmation without its address", () => {
  render(
    <AskPosted
      pin={reviewPin({ id: "p1", status: "approved", state: "uncertain", ask_posted: why })}
    />,
  );

  expect(field()).toHaveAttribute("placeholder", "https://www.pinterest.com/pin/…/ (optional)");
  expect(confirm()).toBeEnabled();
});
